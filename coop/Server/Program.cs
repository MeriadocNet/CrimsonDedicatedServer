using System.Diagnostics;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace CrimsonCoop.Server;

internal sealed class Listener(Identity identity, Room room, Settings config, IWorldDriver? driver = null,
                              bool sharedOnly = false, PlayerSync? saves = null, ManagedTls? managed = null, Accounts? accounts=null,CampAuthority? camp=null)
{
    private long nextConnection;
    private int pending, rejected, tls, helloFailures, timedOut;
    internal int Pending => Volatile.Read(ref this.pending);
    internal int HandshakeLimit => Wire.MaxMembers;
    private async Task Summarize(CancellationToken stop)
    {
        using var timer=new PeriodicTimer(TimeSpan.FromSeconds(15));
        try {
            while(await timer.WaitForNextTickAsync(stop)) FlushFailures();
        } catch(OperationCanceledException) when(stop.IsCancellationRequested) {}
    }
    private void FlushFailures()
    {
        var busy=Interlocked.Exchange(ref rejected,0);
        var ssl=Interlocked.Exchange(ref tls,0);
        var hello=Interlocked.Exchange(ref helloFailures,0);
        var timeout=Interlocked.Exchange(ref timedOut,0);
        if ((busy|ssl|hello|timeout)!=0)
            Log.Warning($"Pre-login connections: TLS={ssl} Hello={hello} Timeout={timeout} Rejected={busy} Pending={Pending}/{HandshakeLimit}.");
    }
    internal WorldAccess Worlds { get; } = new(room,config.Capacity,driver,saves != null);

    internal static string? JoinDenial(Settings settings, bool players, Pair? pair, string nonce,
                                       Kind purpose, Join join)
    {
        if (join.Version != Wire.Version) return "version";
        if (!Wire.Name(join.Name) ||
            (purpose == Kind.PlayerSave ? join.ClientBuild != 4090 :
             purpose == Kind.EnterWorld ? join.ClientBuild <= 0 : join.ClientBuild != 0)) return "auth";

        // Open admission only changes the first TLS request. PlayerSync still
        // requires each player's own signature over this connection's nonce.
        if (join.Proof == "OPEN")
            return settings.OpenJoin && players &&
                purpose is Kind.Join or Kind.CheckWorld or Kind.WatchWorld or Kind.PlayerSave ? null : "auth";
        return pair != null && Wire.Hex(join.Proof) && CryptographicOperations.FixedTimeEquals(
            pair.Proof(nonce,join.Name,purpose,join.ClientBuild), Convert.FromHexString(join.Proof)) ? null : "auth";
    }

    public async Task Serve(TcpListener listener, CancellationToken stop)
    {
        var tasks = new List<Task>();
        using var shutdown = CancellationTokenSource.CreateLinkedTokenSource(stop);
        var summary=Summarize(shutdown.Token);
        try
        {
            while (!stop.IsCancellationRequested)
            {
                var tcp = await listener.AcceptTcpClientAsync(stop);
                tasks.RemoveAll(t => t.IsCompleted);
                if (Pending >= HandshakeLimit || tasks.Count >= config.Capacity + 2*Wire.MaxMembers)
                {
                    tcp.Dispose();
                    Interlocked.Increment(ref rejected);
                    continue;
                }
                Interlocked.Increment(ref this.pending);
                // Managed TLS has a synchronous handshake. Never block the accept
                // loop or use the simulation's worker pool to wait for its input.
                tasks.Add(managed == null ? Task.Run(() => Handle(tcp,shutdown.Token)) :
                    Task.Factory.StartNew(() => Handle(tcp,shutdown.Token), CancellationToken.None,
                        TaskCreationOptions.LongRunning,TaskScheduler.Default).Unwrap());
            }
        }
        catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
        finally
        {
            shutdown.Cancel();
            listener.Stop();
            await Task.WhenAll(tasks);
            await summary;
            FlushFailures();
        }
    }

    private async Task Handle(TcpClient socket, CancellationToken stop)
    {
        using var tcp = socket;
        int id = 0;
        var serial=Interlocked.Increment(ref nextConnection);
        string stage="TLS";
        var start=Stopwatch.GetTimestamp();
        Wire? wire=null;
        string Context()=>$"Connection #{serial} stage={stage} player={id} elapsed={Stopwatch.GetElapsedTime(start).TotalMilliseconds:F0}ms";
        try
        {
            tcp.NoDelay = true;
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stop);
            timeout.CancelAfter(8000);
            var ct = timeout.Token;
            using var abort = managed != null ? ct.Register(tcp.Dispose) : default;
            using Stream stream = managed != null ? managed.Accept(tcp.GetStream()) : new SslStream(tcp.GetStream());
            if (stream is SslStream osStream)
                await osStream.AuthenticateAsServerAsync(new SslServerAuthenticationOptions {
                    ServerCertificate = identity.Cert, AllowRenegotiation = false,
                    EnabledSslProtocols = SslProtocols.Tls12 | SslProtocols.Tls13
                },ct);
            stage="hello";
            var pipe = wire = new Wire(stream);
            string nonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            await pipe.Send(Kind.Challenge,new Challenge(Wire.Version,nonce),ct);
            var hello = await pipe.ReadFrame(ct,Kind.Join,Kind.CheckWorld,Kind.EnterWorld,Kind.WatchWorld,Kind.PlayerSave);
            var purpose = hello.Type;
            var join = hello.Decode<Join>();
            stage=purpose.ToString();
            Interlocked.Decrement(ref this.pending);
            var denial = JoinDenial(config,saves != null,identity.ClientPair,nonce,purpose,join);
            if (purpose == Kind.PlayerSave)
            {
                if (denial != null) Log.Warning("Player transfer request refused.");
                if (denial != null || saves == null)
                    await pipe.Send(Kind.SaveStatus,new SaveStatus(denial ?? "disabled"),ct);
                else await saves.Transfer(pipe,nonce,timeout,accounts,join.Name);
                return;
            }
            if (purpose == Kind.WatchWorld)
            {
                if (denial != null)
                    await pipe.Send(Kind.HostView,new HostView(denial,0,Guid.Empty,0,null),ct);
                else await Worlds.Watch(pipe,timeout);
                return;
            }
            if (purpose != Kind.Join)
            {
                if (denial != null) await pipe.Send(Kind.WorldReply,new WorldReply(denial,0),ct);
                else await Worlds.Handle(pipe, purpose, join, timeout);
                return;
            }
            if(denial==null && accounts!=null && !accounts.Redeem(join.Name,join.Ticket)) denial="auth";
            var result = denial != null ? new Accepted(denial,0) :
                sharedOnly ? new Accepted("world_only",0) : room.Enter(join.Name,accounts!=null);
            id = result.Id;
            uint ready=camp==null ? Wire.LinkReady : camp.LocalDonations ? Wire.CampDeltaReady : Wire.CampReady;
            await pipe.Send(Kind.Accepted,result,ct,hello.Timestamp == Wire.PingHello ? ready : null);
            if (id == 0)
            {
                Log.Warning($"Join denied ({result.Result}).");
                return;
            }
            stage="lobby";
            bool first = true, ping = false;
            Pulse? pending = null, expired = null;
            long sentAt = 0, lastCampAction = -1;
            while (!stop.IsCancellationRequested)
            {
                timeout.CancelAfter(8000);
                var frame = await pipe.ReadFrame(ct,Kind.Position,Kind.Chat,Kind.Rally,Kind.Heartbeat,Kind.Leave,Kind.Pong);
                if(accounts!=null && !accounts.Permitted(join.Name)) break;
                if (frame.Type == Kind.Pong)
                {
                    long arrived = Stopwatch.GetTimestamp();
                    var echo = frame.Decode<Pulse>();
                    if (echo == expired) { expired = null; continue; }
                    if (echo != pending) throw new InvalidDataException();
                    pending = null;
                    double ms = Stopwatch.GetElapsedTime(sentAt, arrived).TotalMilliseconds;
                    if (ms <= Wire.MaxPingMs) room.RecordPing(id, (int)Math.Round(ms));
                    continue;
                }
                var input = frame.Decode<Update>();
                if (frame.Type == Kind.Leave) break;
                if (frame.Type != input.Type) throw new InvalidDataException();
                if (first)
                {
                    ping = hello.Timestamp == Wire.PingHello && frame.Timestamp == Wire.PingConfirm;
                    first = false;
                }
                var snapshot = room.Apply(id,input,ping,accounts);
                // Never hold the room/movement lock over a camp disk commit.
                if(input.Camp is {} poll && camp!=null && accounts!=null && ping && snapshot.HideHost &&
                    snapshot.HostReady && snapshot.PlayerLink==6 && input.Pilot.InWorld) {
                    CampReply? change;
                    long now=Environment.TickCount64;
                    if(poll.Action!=null && (input.Pilot.Paused || !input.Pilot.HasPosition ||
                        input.Pilot.HasVitals && input.Pilot.Hp<=0 || lastCampAction>=0 && now-lastCampAction<250))
                        change=new(poll.Action.Request,"busy",DateTimeOffset.UtcNow.ToUnixTimeSeconds(),null);
                    else {
                        if(poll.Action!=null)lastCampAction=now;
                        change=camp.Sync(join.Name,input.Pilot.Scene,poll);
                    }
                    if(change!=null) {
                        var combined=snapshot with {Camp=change};
                        // A full multilingual chat backlog and the initial camp
                        // snapshot can together exceed the frame limit. Keep
                        // the original chat intact and send camp separately.
                        if(JsonSerializer.SerializeToUtf8Bytes(combined,Wire.Json).Length>Wire.Limit){
                            await pipe.Send(Kind.State,snapshot,ct);
                            combined=combined with {Lines=[]};
                        }
                        snapshot=combined;
                    }
                }
                bool advertiseHeroes=ping && sentAt==0;
                if (ping && (sentAt == 0 ||
                    Stopwatch.GetElapsedTime(sentAt).TotalMilliseconds >= (pending == null ? 1000 : Wire.MaxPingMs)))
                {
                    // One outstanding token per connection, measured only by this server.
                    expired = pending;
                    pending = new Pulse(Guid.NewGuid());
                    sentAt = Stopwatch.GetTimestamp();
                    await pipe.Send(Kind.Ping,pending,ct,advertiseHeroes ? Wire.HeroHello : null);
                }
                await pipe.Send(Kind.State,snapshot,ct,advertiseHeroes ? Wire.HeroConfirm : null);
            }
        }
        catch (Exception ex) when (stop.IsCancellationRequested &&
            ex is OperationCanceledException or IOException or SocketException) {}
        catch (Exception ex) when (stage is "TLS" or "hello" &&
            ex is OperationCanceledException or IOException or SocketException or InvalidDataException or
                  AuthenticationException or JsonException or CryptographicException or ObjectDisposedException)
        {
            if(!stop.IsCancellationRequested) {
                if(ex is OperationCanceledException || Stopwatch.GetElapsedTime(start).TotalSeconds>=8)
                    Interlocked.Increment(ref timedOut);
                else if(stage=="TLS") Interlocked.Increment(ref tls);
                else Interlocked.Increment(ref helloFailures);
            }
        }
        catch (EndOfStreamException) {}
        catch (OperationCanceledException) { Log.Warning($"{Context()} timed out."); }
        catch (Exception ex) when (ex is IOException or SocketException or InvalidDataException or
                                   AuthenticationException or JsonException or CryptographicException)
        { Log.Warning($"{Context()} interrupted ({ex.GetType().Name}, check={wire?.Failure??"transport"})."); }
        catch (Exception ex) { Log.Error($"Failed to handle connection #{id} ({ex.GetType().Name})."); }
        finally
        {
            if(stage is "TLS" or "hello") Interlocked.Decrement(ref this.pending);
            if (id != 0) room.Leave(id);
        }
    }
}

internal static class Program
{
    static readonly string Root = AppContext.BaseDirectory;
    internal static (string? Run, string? StopFile, bool Players, bool HideHost, bool RoomStdin)? ParseOptions(string[] args)
    {
        string? run = null, stopFile = null;
        bool players = false, hideHost = false, roomStdin = false;
        for (int i = 0; i < args.Length; ++i)
        {
            string option = args[i];
            if (option == "--hide-host" && !hideHost) { hideHost = true; continue; }
            if (option == "--room-stdin" && !roomStdin) { roomStdin = true; continue; }
            if (++i >= args.Length) return null;
            if (option == "--world-run" && run==null && Guid.TryParseExact(args[i],"N",out _)) run=args[i];
            else if (option == "--stop-file" && stopFile==null && Path.IsPathFullyQualified(args[i])) stopFile=args[i];
            else if (option == "--players" && !players && args[i]=="4090") players = true;
            else return null;
        }
        if (roomStdin && (!players || run==null)) return null;
        return (run,stopFile,players,hideHost,roomStdin);
    }

    private static bool WorldReady(HostSample host) => host is
        { Ready:true, Running:true, Persistent:true, Build:4090, Pid:>0,
          Actor:{ InWorld:true, HasPosition:true, Paused:false } };

    internal static string? ReadRoomInput()
    {
        if (!Console.IsInputRedirected) return null;
        using var source=Console.OpenStandardInput();
        try { return PlayerSync.ReadRoomKey(source); }
        catch (EndOfStreamException) { return null; }
    }

    // The deployment launcher owns startup progress. This filters console
    // messages only, never the half-second status heartbeat.
    internal sealed class ReportLog(string? mode, bool players, string? run, Func<long>? clock=null)
    {
        private readonly bool steps=mode=="1" && players && run!=null;
        private string? last;
        private long lastAt;

        internal string Next(string detail, bool ready, int online, int inside, int synced, int capacity, bool available)
        {
            if (steps)
            {
                // Stay silent until the first player, but report the last departure.
                // Retain the previous counts through temporary world pauses.
                if (!ready || last==null && online==0 && synced==0) return "";
                string line=$"Players={online}/{capacity} InWorld={inside} Synced={synced} Seats={(available ? "available" : "full")}";
                if (last==line) return "";
                return last=line;
            }
            long now=clock?.Invoke() ?? Environment.TickCount64;
            if (detail==last && now-lastAt<30000) return "";
            lastAt=now;
            return last=detail;
        }
    }

    internal static (byte[] Json, string Line) ReportData(Settings config, Room room, HostSample host,
        string? run, bool players, bool stopped, (string Reason, bool Available, int? Count) access,
        ReportLog? log=null)
    {
        var (online,inside,score) = room.Counts();
        string state = stopped ? "stopped" : inside>0 ? "active" : online>0 ? "lobby" : "waiting";
        var reason = players && access.Reason == "no_driver" ? "players" : access.Reason;
        // The save service checks the launcher sample, not the faster local
        // actor feed. Use that same baseline and the live seat count here.
        bool ready = !stopped && players && run != null && WorldReady(room.Host);
        bool canInvite = ready && room.HideHost && !room.SeatsFull();
        string line = $"Online={online} InWorld={inside} Host={host.State} RallyScore={score} State={state} WorldAccess={reason} NativeGuests={access.Count?.ToString() ?? "unknown"}" +
            $" HostPid={host.Pid} PlayerLink={host.PlayerLink?.ToString() ?? "unknown"} SyncedGuests={host.SyncedGuests} CanInvite={canInvite}";
        if (log!=null)
            line=log.Next(line,ready,online,inside,host.SyncedGuests,config.Capacity,
                room.HideHost ? canInvite : online<config.Capacity && host.SyncedGuests<config.Capacity);
        var current = new { Pid = Environment.ProcessId, Utc=DateTimeOffset.UtcNow,
            config.BindAddress,config.Port,config.Capacity, OpenJoin=players && config.OpenJoin,
            State=state,Online=online,InWorld=inside,
            Score=score, HostState=host.State, HostReady=host.Ready, HostRunning=host.Running,
            HostPid=host.Pid, host.PlayerLink, host.SyncedGuests, room.HideHost, CanInvite=canInvite,
            NativeRemoteActors=access.Count, WorldRun=run, WorldAccess=reason,
            NativeGuestJoinSupported=access.Available, SharedSaveOnly=run != null && !players, PlayerSaves=players };
        return (JsonSerializer.SerializeToUtf8Bytes(current),line);
    }

    public static async Task<int> Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        bool initialize = args is ["--init"];
        if (ParseOptions(initialize ? [] : args) is not {} options)
        {
            Log.Critical("Invalid startup arguments.");
            return 2;
        }
        var (run,stopFile,players,hideHost,roomStdin) = options;
        try
        {
            string? roomKey = roomStdin ? ReadRoomInput() : null;
            if (roomStdin && roomKey==null)
            {
                Log.Critical("Missing or incomplete redirected room input.");
                return 2;
            }
            using var lease = new FileStream(Path.Combine(Root,"server.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
            var config = Settings.Init(Root);
            bool openJoin=config.OpenJoin && (initialize || players);
            using var identity = Identity.Open(Root,openJoin);
            Log.Info("Crimson Desert Co-op | CD/2 | Host 4090 | Client 4090");
            if (openJoin) Log.Info("Players connect by server address and port. No shared key is needed.");
            else if (identity.ClientPair==null)
                Log.Warning("All client access disabled. No legacy client credential and " +
                    (config.OpenJoin ? "open access requires --players 4090." : "OpenJoin is disabled."));
            if (initialize)
            {
                Console.WriteLine("Host certificate SHA256 " +
                    identity.Cert.GetCertHashString(System.Security.Cryptography.HashAlgorithmName.SHA256));
                return 0;
            }
            using var stop = new CancellationTokenSource();
            using var listener = new TcpListener(config.Listen());
            listener.Server.ExclusiveAddressUse = true;
            listener.Start(config.Capacity+8);
            using var feed = HostFeed.Open(players,run);
            var room = new Room(config.Capacity,readHost:feed == null ? null : feed.Read,hideHost:hideHost);
            string dataRoot = Path.GetFullPath(Path.Combine(Root,"../../../ServerData"));
            string game = Path.Combine(dataRoot,"Runtime","status.json");
            bool ReadyForPull() => WorldReady(HostSample.Read(game,run));
            // Only the invitation calculation sees the launcher's per-run input.
            // The listener authenticates with the original identity throughout.
            var roomPair = roomKey==null ? identity.Pair : identity.Pair with { Key=roomKey };
            var saves = players ? new PlayerSync(new PlayerStore(Path.Combine(dataRoot,"PlayerSaves")),
                roomPair,run,hideHost ? ReadyForPull : null,hideHost ? room.SeatsFull : null,dataRoot) : null;
            bool sharedOnly = run != null && !players;
            var managed = Environment.GetEnvironmentVariable("CRIMSON_SERVER_TLS") == "managed"
                ? new ManagedTls(Path.Combine(Root,"private","server.pfx"),identity) : null;
            if (managed != null) Log.Info("In-process TLS enabled for sandbox hosting.");
            var accounts=players && hideHost ? new Accounts(Path.Combine(Root,"private","Players")) : null;
            if(accounts!=null)
            {
                Log.Info("Account login required. Console: admin add NAME | admin remove NAME | ban NAME | unban NAME");
                _=Task.Run(() => {
                    using var input=new StreamReader(Console.OpenStandardInput(),Encoding.UTF8);
                    while(!stop.IsCancellationRequested && input.ReadLine() is {} line)
                        try { if(!accounts.Command(line)) Log.Warning("Unknown account or command."); }
                        catch(Exception e){ Log.Error($"Account update failed ({e.GetType().Name})."); }
                });
            }
            var camp=accounts==null ? null : CampAuthority.Open(Path.Combine(dataRoot,"Camp"));
            if(camp!=null) Log.Info(camp.LocalDonations
                ? "Shared camp enabled. Trusting authenticated players' local resource deltas."
                : "Shared camp preview enabled. Independent debit confirmation required.");
            var service = new Listener(identity,room,config,camp:camp,sharedOnly:sharedOnly,saves:saves,managed:managed,accounts:accounts);
            if (sharedOnly) Log.Info("Shared save only. Local campaign sessions are disabled.");
            if (players) Log.Info("Per-player saves enabled. World progress belongs to the host game.");
            if (players && config.OpenJoin) Log.Info("Open lobby enabled. Player saves still require a signed request.");
            if (hideHost) Log.Info("Host actor hidden from CD/2 clients.");
            string status = Path.Combine(Root,"status.json");
            ConsoleCancelEventHandler interrupt = (_,e) => { e.Cancel=true; stop.Cancel(); };
            Console.CancelKeyPress += interrupt;
            Log.Info($"Listening on TCP {listener.LocalEndpoint} | Capacity {config.Capacity} | Press Ctrl+C to stop.");
            var reportLog=new ReportLog(Environment.GetEnvironmentVariable("CRIMSON_HOST_STEPS"),players,run);
            void Report(bool stopped)
            {
                // Keep the launcher's immutable samples for WorldAccess. Live
                // lobby positions must not mutate a numbered world snapshot.
                var host = room.Host = HostSample.Read(game,run);
                if (feed != null && !stopped)
                {
                    feed.Baseline = host;
                    host = feed.Read();
                }
                var (json,line) = ReportData(config,room,host,run,players,stopped || stop.IsCancellationRequested,
                                            service.Worlds.Status,reportLog);
                if (!players && line.Length!=0) Log.Info(line);
                File.WriteAllBytes(status+".tmp",json);
                for (int attempt = 1; ; attempt++)
                {
                    try { File.Move(status+".tmp",status,true); break; }
                    catch (Exception e) when (attempt < 8 && e is IOException or UnauthorizedAccessException)
                    {
                        if (attempt == 4) Log.Error("Status file is busy. Retrying write.");
                        Thread.Sleep(20 * attempt);
                    }
                }
            }
            var running = service.Serve(listener,stop.Token);
            try
            {
                do
                {
                    if (stopFile != null && File.Exists(stopFile)) break;
                    camp?.Tick();
                    Report(false);
                    await Task.WhenAny(running,Task.Delay(500,stop.Token));
                } while (!running.IsCompleted && !stop.IsCancellationRequested);
            }
            finally
            {
                stop.Cancel();
                await running;
                Report(true);
                Console.CancelKeyPress -= interrupt;
            }
            return 0;
        }
        catch (SocketException) { Log.Critical("Cannot bind the listener. Check the IP address and port in server.json."); }
        catch (Exception e) when (e is InvalidDataException or JsonException or CryptographicException)
        { Log.Critical("Check server.json, host identity, certificate and expiration date."); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException)
        { Log.Critical("Cannot access deployment files. Check directory permissions and other running instances."); }
        catch (Exception e) { Log.Critical($"Co-op server stopped unexpectedly ({e.GetType().Name})."); }
        return 1;
    }
}
