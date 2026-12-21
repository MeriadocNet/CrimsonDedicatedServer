using System.Text.Json;

namespace CrimsonCoop.Server;

internal readonly record struct GuestLink(ulong Epoch, byte Status);

// World evidence comes from the existing launcher, never a network client.
internal sealed record HostSample(string State, bool Ready, bool Running, Pilot? Actor = null,
                                  bool Persistent = false, Guid Instance = default, long Tick = 0, int Build = 0,
                                  int Pid = 0, byte? PlayerLink = null)
{
    // Only the game can establish a reciprocal link. Lobby IDs, participant
    // names and relay slots have independent lifetimes and must not be equated.
    internal GuestLink[]? Guests { get; init; }
    internal int SyncedGuests => Guests?.Count(g => g.Status == 6) ?? (PlayerLink == 6 ? 1 : 0);
    internal byte? LinkFor(ulong? epoch)
    {
        if (Guests == null) return epoch == null ? PlayerLink : null;
        if (epoch is > 0)
            foreach (var guest in Guests)
                if (guest.Epoch == epoch) return guest.Status;
        return null;
    }

    public static HostSample Read(string path, string? run)
    {
        if (run is null) return new("off",false,false);
        try
        {
            using var file = new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite | FileShare.Delete);
            if (file.Length > 262144) throw new InvalidDataException();
            using var json = JsonDocument.Parse(file);
            var root = json.RootElement;
            if (root.GetProperty("run").GetString() != run ||
                Math.Abs(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0 - root.GetProperty("time").GetDouble()) >= 6)
                return new("waiting",false,false);
            string? phase = root.GetProperty("phase").GetString();
            if (phase != "monitoring") return new(phase ?? "unknown",false,false);
            if (!root.GetProperty("loopback_verified").GetBoolean()) return new("starting",false,false);
            string field = root.GetProperty("field").GetString() ?? "unknown";
            bool bound = field == "field_bound";
            string? mode = root.TryGetProperty("mode",out var modeValue) ? modeValue.GetString() : null;
            if (mode is not ("host" or "private" or "headless")) return new("waiting",false,false);
            bool persistent = root.TryGetProperty("project_save_locked", out var owns) && owns.ValueKind == JsonValueKind.True
                && root.TryGetProperty("slots", out var slots) && slots.TryGetInt32(out int count) && count > 0;
            int build = root.TryGetProperty("build",out var version) && version.GetString() == "1.0.0.4090" ? 4090 : 0;
            // A Null probe or copied-save trial must not announce a usable
            // world, even if a single sample happens to have a bound actor.
            if (mode == "headless" && (!persistent || !bound || build != 4090 ||
                !root.TryGetProperty("requested_renderer",out var renderer) || renderer.GetString() != "null" ||
                !root.TryGetProperty("graphics",out var graphics) || graphics.GetString() != "Null" ||
                !root.TryGetProperty("null_world_verified",out var verified) || verified.ValueKind != JsonValueKind.True))
                return new(bound ? "waiting" : field,false,false);
            bool moving = bound && root.GetProperty("field_paused").ValueKind == JsonValueKind.False &&
                root.GetProperty("clock_delta_ms").ValueKind == JsonValueKind.Number &&
                root.GetProperty("clock_delta_ms").GetDouble() > 0;
            Pilot? pilot = bound && root.TryGetProperty("coop_host",out var data)
                ? data.Deserialize<Pilot>(Wire.Json) : null;
            var instance = root.TryGetProperty("coop_instance",out var tag)
                && Guid.TryParseExact(tag.GetString(),"N",out var guid) ? guid : Guid.Empty;
            long tick = root.TryGetProperty("sample",out var number) && number.TryGetInt64(out var index) ? index : 0;
            int pid = root.TryGetProperty("game_pid",out var process) && process.ValueKind == JsonValueKind.Number
                && process.TryGetInt32(out int value) && value > 0 ? value : 0;
            return new(field,bound,moving,pilot is { InWorld:true } && pilot.Valid() ? pilot : null,
                persistent,instance,tick,build,pid);
        }
        catch (Exception e) when (e is IOException or InvalidOperationException or JsonException
            or KeyNotFoundException or UnauthorizedAccessException or InvalidDataException or FormatException)
        { return new("waiting",false,false); }
    }
}

internal sealed class Room(int capacity, Func<long>? monotonic = null, Func<HostSample>? readHost = null,
                           bool hideHost = false, IGameActions? gameActions=null)
{
    private sealed class Player(int id, string name)
    {
        public readonly int Id = id;
        public readonly string Name = name;
        public Pilot Pilot = Pilot.Idle;
        public long Last, LastChat = -1000, LastLine, Window;
        public int Rate;
        public int Choice;
        public byte? HeroRecord;
        public byte ActiveHero;
        public Guid Request;
        public string Result="";
        public long LastRequest=-500;
        public readonly HashSet<Guid> Grants=[];
        public int? PingMs;
        public long MeasuredAt;
        public int? FreshPing(long now) => now - MeasuredAt < Wire.MaxPingMs ? PingMs : null;
        public Pilot Fresh(long now) => now - Last < 1500 ? Pilot : Pilot.Idle;
    }

    private readonly Lock gate = new();
    private readonly Dictionary<int,Player> players = [];
    private readonly Queue<ChatLine> lines = new();
    private readonly Func<long> clock = monotonic ?? (() => Environment.TickCount64);
    private int next, score;
    private long nextLine, expires, cooldown;
    private Marker? rally;
    public volatile HostSample Host = new("off",false,false);
    internal bool HideHost { get; } = hideHost;

    internal bool SeatsFull()
    {
        // A lobby member can already be one of the confirmed players. Never
        // add these two counts, and do not reserve a seat during a save read.
        lock (gate)
            return players.Count >= capacity || (readHost?.Invoke() ?? Host).SyncedGuests >= capacity;
    }

    public Accepted Enter(string? name,bool authenticated=false)
    {
        if (name == null || !Wire.Name(name) || name is "主机角色" or "小队")
            return new("name",0);
        lock(gate)
        {
            bool InUse(string alias) => players.Values.Any(p => p.Name.Equals(alias,StringComparison.OrdinalIgnoreCase));
            // This is a display alias only. The save identity is never derived
            // from the server-assigned number or changed by a name collision.
            if (!authenticated && name.Equals("User0",StringComparison.OrdinalIgnoreCase))
            {
                int n = 0;
                do { name = FormattableString.Invariant($"User{n++}"); } while (InUse(name));
            }
            else if (InUse(name)) return new("name",0);
            if (players.Count >= capacity) return new("full",0);
            int id = checked(++next);
            players.Add(id,new Player(id,name));
            Presence(name,"joined");
            return new("ok",id);
        }
    }

    private void Presence(string name,string verb)
    {
        var (online,inside,_)=Counts();
        int synced=Host.SyncedGuests;
        Log.Info($"<{name}> {verb} the game.");
        Log.Info($"Players={online}/{capacity} InWorld={inside} Synced={synced} Seats={(online>=capacity||synced>=capacity?"full":"available")}");
    }

    private readonly Encounters encounters=new(monotonic);
    internal void Observe(Action<Encounters> observation)
    {
        lock(gate) observation(encounters);
    }

    internal bool Travel(int actor,Accounts accounts,float x,float z)
    {
        lock(gate)
        {
            if(!players.TryGetValue(actor,out var p)||!accounts.Permitted(p.Name,true)
                || !(Math.Abs(x)<=100000 && Math.Abs(z)<=100000)
                || p.Fresh(clock()) is not { InWorld:true,HasPosition:true } pilot || gameActions==null) return false;
            if(!gameActions.ConfirmMapTravel(actor,pilot.Scene,x,z,out var ground)||!float.IsFinite(ground)) return false;
            Log.Info($"<{p.Name}> confirmed map travel scene={pilot.Scene} position=({x},{ground},{z})");
            return true;
        }
    }

    private void RequestAction(Player sender,PartyAction a,Accounts accounts,long now)
    {
        if(a.Request==Guid.Empty || a.Request==sender.Request) return;
        sender.Request=a.Request;
        sender.Result="denied";
        if(now-sender.LastRequest<500) { sender.Result="busy"; return; }
        sender.LastRequest=now;
        if(a.Character is >=1 and <=3 && a.Target==0 && a.Item==0 && a.Quantity==0)
        {
            sender.Choice=a.Character;
            bool applied=gameActions?.SwitchCharacter(sender.Id,a.Character)==true;
            sender.Result=applied?"switched":"choice";
            Log.Info($"<{sender.Name}> character {sender.Result} id={a.Character}");
            return;
        }
        if(a.Character!=0 || !accounts.Permitted(sender.Name,true) || a.Item<=0 ||
            a.Destination is not (ItemDestination.Backpack or ItemDestination.PersonalStorage) ||
            a.Quantity is <1 or >999 || !players.TryGetValue(a.Target,out var target) ||
            !target.Fresh(now).InWorld || !accounts.Permitted(target.Name)) return;
        var order=new Grant(a.Request,target.Id,a.Item,a.Quantity,a.Destination);
        if(gameActions==null) sender.Result="unavailable";
        else if(sender.Grants.Count>=4096 || !sender.Grants.Add(a.Request)) sender.Result="duplicate";
        else
        {
            try
            {
                var receipt=gameActions.GiveItem(order);
                sender.Result=receipt==order?"granted":receipt==null?"rejected":"unconfirmed";
            }
            catch(Exception) { sender.Result="unconfirmed"; }
        }
        Log.Info($"<{sender.Name}> item {sender.Result} target=<{target.Name}> destination={a.Destination} id={a.Item} quantity={a.Quantity} request={a.Request:N}");
    }

    public void Leave(int id)
    {
        lock(gate)
        {
            encounters.Remove(id);
            if(players.Remove(id,out var removed)) Presence(removed.Name,"left");
            if (rally?.Owner == id) rally = null;
            if (players.Count == 0) { rally = null; lines.Clear(); score = 0; cooldown = 0; }
        }
    }

    private void Say(string name, string text)
    {
        lines.Enqueue(new(++nextLine,name,text));
        if (lines.Count > Wire.MaxLines) lines.Dequeue();
    }

    private Marker? Step(long now, Player player, bool mark, HostSample sample)
    {
        var p = player.Pilot;
        if (now >= expires) rally = null;
        if (mark && rally == null && now >= cooldown && p.HasPosition && !p.Paused && (!p.HasVitals || p.Hp>0))
        {
            rally = new(player.Id,player.Name,p.Scene,p.X,p.Y,p.Z,90);
            expires = now+90000;
            cooldown = now+5000;
            Say("小队",$"{player.Name} 发起了集合");
        }
        if (rally is not {} point) return null;
        static float Square(float x) => x*x;
        bool Arrived(Pilot b) => b.HasPosition && !b.Paused && b.Scene == point.Scene &&
            (!b.HasVitals || b.Hp > 0) && Square(b.X-point.X)+Square(b.Y-point.Y)+Square(b.Z-point.Z)<=36;
        if (players.TryGetValue(point.Owner,out var leader) && Arrived(leader.Fresh(now)) &&
            (players.Values.Any(q => q != leader && Arrived(q.Fresh(now))) ||
             !HideHost && sample is { Running:true, Actor:{} host } && Arrived(host)))
        {
            score++;
            rally = null;
            Say("小队",$"集合成功 · 本局 {score} 分");
            return null;
        }
        return point with { SecondsLeft = (int)((expires-now+999)/1000) };
    }

    internal void RecordPing(int id, int elapsedMs)
    {
        if (elapsedMs is < 0 or > Wire.MaxPingMs) throw new InvalidDataException();
        lock(gate)
        {
            var player = players[id];
            player.PingMs = elapsedMs;
            player.MeasuredAt = clock();
        }
    }

    public Snapshot Apply(int id, Update input, bool includePing = false, Accounts? accounts=null)
    {
        if (input.ActiveHero>3 || input.HeroRecord is >31 || !input.Pilot.Valid() || input.Chat != null && (!Wire.Message(input.Chat) || input.Rally))
            throw new InvalidDataException();
        lock(gate)
        {
            var player = players[id];
            long now = clock();
            if (now - player.Window >= 1000) { player.Window = now; player.Rate = 0; }
            if (++player.Rate > 80) throw new InvalidDataException();
            player.Last = now;
            player.Pilot = input.Pilot;
            if(accounts!=null && input.Action is {} request) RequestAction(player,request,accounts,now);
            if (input.Chat is {} msg && now - player.LastChat >= 350)
            {
                player.LastChat = now;
                Say(player.Name,msg);
            }
            var host = readHost?.Invoke() ?? Host;
            // Actor metadata never authorizes actions or selects a remote load template.
            var slot=includePing && HideHost && accounts!=null && player.Pilot.InWorld &&
                input.LinkEpoch.HasValue && host.LinkFor(input.LinkEpoch)==6 ? input.HeroRecord : null;
            encounters.Focus(id,player.Pilot.Scene,slot.HasValue && input.FocusActive && host.Ready &&
                !player.Pilot.Paused && player.Pilot.HasPosition && (!player.Pilot.HasVitals || player.Pilot.Hp>0),now);
            byte hero=slot.HasValue ? input.ActiveHero : (byte)0;
            if(player.ActiveHero!=hero) {
                player.ActiveHero=hero;
                if(hero!=0) {
                    var label=hero switch {1=>"Kliff",2=>"Damiane",3=>"Oongka",_=>"Unknown"};
                    Log.Info($"<{player.Name}> observed character={label}");
                }
            }
            if(player.HeroRecord!=slot)
            {
                player.HeroRecord=slot;
                if(slot!=null) Log.Info($"<{player.Name}> controlled character record={slot}");
            }
            var point = accounts==null ? Step(now,player,input.Rally,host) : null;
            var chat = lines.Where(l => l.Id > player.LastLine).ToArray();
            player.LastLine = nextLine;
            bool multi = includePing && input.LinkEpoch.HasValue && host.Guests != null;
            return new(id,capacity,players.Values.Select(q => new Member(q.Id,q.Name,q.Fresh(now),
                includePing ? q.FreshPing(now) : null,q.Choice,q.Fresh(now).InWorld ? q.HeroRecord : null,
                q.Fresh(now).InWorld ? q.ActiveHero : (byte)0)).ToArray(),
                chat,point,score,host.Ready,HideHost ? null : host.Actor,host.State,
                includePing ? host.LinkFor(input.LinkEpoch) : null,includePing && HideHost,
                multi ? input.LinkEpoch : null,multi ? host.SyncedGuests : null,
                accounts==null ? null : new PartyView(accounts.Permitted(player.Name,true),gameActions!=null,
                    encounters.HasFocus(now) ? encounters.TimeScale(player.Pilot,players.ToDictionary(k=>k.Key,k=>k.Value.Fresh(now)),now) : 1f,
                    player.Request,player.Result,player.Pilot.InWorld ? encounters.Snapshot(id,player.Pilot.Scene) : null));
        }
    }

    public (int Online, int InWorld, int Score) Counts()
    {
        lock(gate)
        {
            long now = clock();
            return (players.Count,players.Values.Count(p => p.Fresh(now).InWorld),score);
        }
    }
}
