namespace CrimsonCoop.Server;

// Only a local game implementation can issue a guest and confirm its presence.
// A display name is not proof of game ownership. Join must also require the
// game's own authorization and must return null if the game declines. No
// implementation is selected from server.json or accepted from a remote peer.
internal interface IWorldDriver
{
    int Build { get; }
    IWorldGuest? Join(string name);
}

// Dispose must remove this particular guest, never another slot or the host.
// Calls are serialized. Step consumes an intent, not a simulation time step:
// the game clock advances independently of the number and rate of players.
internal interface IWorldGuest : IDisposable
{
    uint Actor { get; }
    WorldFrame Initial { get; }
    WorldFrame Refresh();
    WorldFrame Step(Controls input);
}

internal sealed class WorldAccess(Room room, int capacity, IWorldDriver? driver, bool players = false)
{
    private readonly object gate = new();
    private readonly Dictionary<uint,string> active = [];
    private string CheckHost(HostSample host)
    {
        if (host.State == "off") return "off";
        if (!host.Ready || host.State != "field_bound") return "loading";
        if (!host.Persistent) return "no_save";
        if (host.Actor is not { InWorld:true } || !host.Actor.Valid() ||
            host.Instance == Guid.Empty || host.Tick <= 0) return "no_host";
        if (host.Build <= 0 || driver != null && driver.Build != host.Build) return "build";
        if (!host.Running || host.Actor.Paused) return "paused";
        // CD/2 native world frames require a host actor. Never admit a
        // hidden host through a protocol which cannot redact that actor.
        return driver is null || room.HideHost ? "no_driver" : "ready";
    }

    private HostView Inspect()
    {
        lock (gate)
        {
            var host = room.Host;
            string reason = CheckHost(host);
            if (room.HideHost && reason is "no_driver" or "paused") reason = "no_host";
            if (players && reason == "no_driver") reason = "players";
            if (reason == "ready" && active.Count >= capacity) reason = "full";
            return reason is "ready" or "full" or "no_driver" or "paused" or "players"
                ? new(reason,host.Build,host.Instance,host.Tick,host.Actor)
                : new(reason,0,Guid.Empty,0,null);
        }
    }

    internal async Task Watch(Wire wire, CancellationTokenSource timeout)
    {
        using var rate = new PeriodicTimer(TimeSpan.FromSeconds(1));
        do
        {
            timeout.CancelAfter(5000);
            var view = Inspect();
            await wire.Send(Kind.HostView,view,timeout.Token);
            var ack = (await wire.Receive<WorldPoll>(timeout.Token,Kind.WorldPoll)).Value;
            if (ack.Sequence != view.Tick) throw new InvalidDataException();
        } while (await rate.WaitForNextTickAsync(timeout.Token));
    }

    internal (string Reason, bool Available, int? Count) Status
    {
        get
        {
            lock (gate)
            {
                string reason = CheckHost(room.Host);
                bool available = reason == "ready";
                return (available && active.Count >= capacity ? "full" : reason,
                    available, available ? active.Count : null);
            }
        }
    }

    private static bool Confirmed(WorldFrame frame, uint actor, HostSample host)
        => frame.Valid(actor) && frame.Instance == host.Instance && host.Actor?.Scene == frame.Scene;

    private (WorldReply Reply,IWorldGuest? Guest) Admit(Kind purpose, Join request)
    {
        lock (gate)
        {
            int build = driver?.Build ?? 0;
            var (reason, available, _) = Status;
            if (purpose != Kind.EnterWorld || !available || reason != "ready" || driver == null)
                return (new(reason,build),null);
            if (request.ClientBuild != build) return (new("build",build),null);
            if (active.Values.Contains(request.Name,StringComparer.OrdinalIgnoreCase))
                return (new("name",build),null);
            var bound = room.Host;
            if (CheckHost(bound) != "ready") return (new("unconfirmed",build),null);
            var guest = driver.Join(request.Name);
            if (guest is null) return (new("unconfirmed",build),null);
            bool admitted = false;
            try
            {
                var actor = guest.Actor;
                var frame = guest.Initial;
                var current = room.Host;
                if (CheckHost(current) != "ready" || current.Instance != bound.Instance ||
                    !Confirmed(frame, actor, current) || !active.TryAdd(actor,request.Name))
                    return (new("unconfirmed",build),null);
                admitted = true;
                return (new("joined",build,actor,frame),guest);
            }
            finally
            {
                if (!admitted) guest.Dispose();
            }
        }
    }

    internal async Task Handle(Wire wire, Kind purpose, Join request, CancellationTokenSource timeout)
    {
        var (reply,guest) = Admit(purpose, request);
        try
        {
            var ct = timeout.Token;
            await wire.Send(Kind.WorldReply,reply,ct);
            if (guest is null) return;
            var last = reply.Initial!;
            long sequence = 0, window = Environment.TickCount64;
            long? pausedSince = null;
            int messages = 0;
            Log.Info("Server world confirmed a guest actor.");
            while (!ct.IsCancellationRequested)
            {
                timeout.CancelAfter(5000);
                Controls? input = null;
                ++sequence;
                if (pausedSince.HasValue)
                {
                    if ((await wire.Receive<WorldPoll>(ct,Kind.WorldPoll)).Value.Sequence != sequence)
                        throw new InvalidDataException();
                }
                else input = (await wire.Receive<Controls>(ct,Kind.Controls)).Value;
                long now = Environment.TickCount64;
                if (now - window >= 1000) { window = now; messages = 0; }
                if (++messages > 40 || input != null && (input.Sequence != sequence || input.SeenTick != last.Tick ||
                    !input.Valid() || (input.Target != 0 && !last.Actors.Any(a => a.Id == input.Target))))
                    throw new InvalidDataException();
                string? notice = null;
                lock (gate)
                {
                    var host = room.Host;
                    string state = CheckHost(host);
                    if (guest.Actor != reply.Actor || !Confirmed(last,reply.Actor,host))
                        notice = "changed";
                    else if (state == "paused")
                    {
                        pausedSince ??= now;
                        notice = now - pausedSince > 120000 ? "expired" : "paused";
                    }
                    else if (state != "ready") notice = "unconfirmed";
                    else
                    {
                        var next = input == null ? guest.Refresh() : guest.Step(input);
                        pausedSince = null;
                        if (next.Tick < last.Tick || next.GameTimeMs < last.GameTimeMs ||
                            next.Instance != last.Instance || !Confirmed(next,reply.Actor,room.Host))
                            notice = "unconfirmed";
                        else last = next;
                    }
                }
                await wire.Send(Kind.WorldState,new WorldStep(sequence,notice == null ? last : null,notice),ct);
                if (notice != null && notice != "paused") return;
            }
        }
        finally
        {
            if (guest != null)
            {
                lock (gate)
                {
                    active.Remove(reply.Actor);
                    guest.Dispose();
                }
                Log.Info("Server world released the guest actor.");
            }
        }
    }
}
