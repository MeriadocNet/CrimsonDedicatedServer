using System.Net.Sockets;

namespace CrimsonCoop;

// This protocol carries gameplay intent and typed server state only. It cannot
// select a save, supply actor ownership, set HP, or forward engine messages.
internal enum ActionKey : byte { None, Jump, Dodge, Attack, Interact }
internal enum ActorKind : byte { Host, Guest, Npc, Enemy, Object }
internal sealed record Controls(long Sequence, long SeenTick, float Strafe, float Forward,
    float Facing, ActionKey Action = ActionKey.None, uint Target = 0)
{
    internal bool Valid() => Sequence > 0 && SeenTick >= 0 &&
        Strafe * Strafe + Forward * Forward <= 1.0001f && Math.Abs(Facing) <= MathF.PI &&
        Enum.IsDefined(Action) && (Target == 0 || Action is ActionKey.Attack or ActionKey.Interact);
}

internal sealed record WorldActor(uint Id, ActorKind Kind, Pilot State, uint Activity);

// Identifiers are local to this run. A new world must receive a new instance ID.
internal sealed record WorldFrame(Guid Instance, long Tick, uint Scene, long GameTimeMs, WorldActor[] Actors)
{
    internal bool Valid(uint own)
    {
        if (own == 0 || Instance == Guid.Empty || Tick < 0 || GameTimeMs < 0 ||
            Actors is not { Length: > 0 and <= 48 }) return false;
        HashSet<uint> ids = [];
        var found = false;
        int hosts = 0;
        foreach (var actor in Actors)
        {
            if (actor is null || actor.Id == 0 || !ids.Add(actor.Id) || !Enum.IsDefined(actor.Kind)
                || actor.State is not { InWorld:true, HasPosition:true } p || !p.Valid() || p.Scene != Scene)
                return false;
            if (actor.Id == own) found = actor.Kind == ActorKind.Guest;
            if (actor.Kind == ActorKind.Host) ++hosts;
        }
        return found && hosts == 1;
    }
}

internal sealed record WorldReply(string Result, int Build, uint Actor = 0, WorldFrame? Initial = null);
internal sealed record WorldStep(long Sequence, WorldFrame? State,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition=System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    string? Notice = null);
internal sealed record WorldPoll(long Sequence);

// A read-only inspection has no local character or control channel.
internal sealed record HostView(string Access, int Build, Guid Instance, long Tick, Pilot? Host)
{
    internal bool Valid()
    {
        if (Host == null)
            return Instance == Guid.Empty && Tick == 0 && Build == 0 &&
                Access is "auth" or "version" or "off" or "no_save" or "loading" or "no_host" or "build";
        return Build == 4090 && Instance != Guid.Empty && Tick > 0 && Host.InWorld && Host.Valid()
            && (Access == "paused" || (!Host.Paused && Access is "no_driver" or "ready" or "full" or "players"));
    }
}

internal static class WorldSession
{
    internal static string Explain(string result) => result switch
    {
        "auth" => "服务器拒绝访问，请确认是否允许直连",
        "version" => "服务器不支持此版本的世界协议",
        "off" => "仅大厅运行，服务端未启动游戏世界",
        "no_save" => "主机未使用持久化的服务端存档",
        "loading" => "服务端存档尚未载入，暂时无法进入",
        "paused" => "主机场景已暂停，请等主机恢复游戏",
        "no_driver" => "主机缺少原生多人接口，不能加入存档",
        "players" => "主机已读档 · 使用独立角色存档联机",
        "no_host" => "等待主机确认当前场景和角色",
        "changed" => "服务端已切换世界，请重新申请入场",
        "expired" => "主机长时间暂停，请在恢复后重新入场",
        "build" => "游戏版本与服务端的原生接口不兼容",
        "full" => "服务端世界已满",
        "name" => "昵称已被使用",
        "ready" => "主机允许申请入场，尚未加入",
        "unconfirmed" => "主机未确认独立访客角色",
        _ => "当前无法进入服务端世界"
    };

    internal static Task WatchAsync(string endpoint, string name, Pair pair,
        Action<HostView> receive, CancellationToken stop)
        => WatchAsync(endpoint,name,ClientAccess.Paired(pair),receive,stop);

    internal static async Task WatchAsync(string endpoint, string name, ClientAccess access,
        Action<HostView> receive, CancellationToken stop)
    {
        using var life = CancellationTokenSource.CreateLinkedTokenSource(stop);
        life.CancelAfter(10000);
        using var tcp = new TcpClient();
        using var wire = await Session.OpenAsync(tcp, endpoint, name, access, Kind.WatchWorld, 0, life.Token);
        HostView? last = null;
        long updated = Environment.TickCount64;
        while (true)
        {
            life.CancelAfter(5000);
            var view = (await wire.Receive<HostView>(life.Token, Kind.HostView)).Value;
            if (!view.Valid()) throw new InvalidDataException();
            if (view.Access is "auth" or "version") throw new SessionError(Explain(view.Access));
            if (last != null && view.Host != null && view.Instance == last.Instance)
            {
                if (view.Tick < last.Tick || view.Host.Scene != last.Host?.Scene ||
                    view.Tick == last.Tick && view.Host != last.Host) throw new InvalidDataException();
                if (view.Tick > last.Tick) updated = Environment.TickCount64;
                else if (Environment.TickCount64 - updated >= 6000)
                    throw new SessionError("主机状态已过期，请重新检查");
            }
            else updated = Environment.TickCount64;
            last = view;
            receive(view);
            life.Token.ThrowIfCancellationRequested();
            await wire.Send(Kind.WorldPoll,new WorldPoll(view.Tick),life.Token);
        }
    }

    internal static Task<string> CheckAsync(string endpoint, string name, Pair pair, CancellationToken stop)
        => CheckAsync(endpoint,name,ClientAccess.Paired(pair),stop);

    internal static async Task<string> CheckAsync(string endpoint, string name, ClientAccess access, CancellationToken stop)
    {
        using var life = CancellationTokenSource.CreateLinkedTokenSource(stop);
        life.CancelAfter(10000);
        using var tcp = new TcpClient();
        using var wire = await Session.OpenAsync(tcp, endpoint, name, access, Kind.CheckWorld, 0, life.Token);
        var reply = (await wire.Receive<WorldReply>(life.Token, Kind.WorldReply)).Value;
        if (reply.Actor != 0 || reply.Initial != null || reply.Result == "joined")
            throw new InvalidDataException();
        return Explain(reply.Result);
    }

    // Used by a game client adapter. The adapter must not load a local campaign.
    internal static async Task RunAsync(string endpoint, string name, Pair pair, int build,
        Func<long,long,Controls> controls, Action<uint,WorldFrame> apply, CancellationToken stop,
        Action<bool>? setPaused = null)
    {
        if (build <= 0) throw new SessionError(Explain("build"));
        using var life = CancellationTokenSource.CreateLinkedTokenSource(stop);
        life.CancelAfter(10000);
        using var tcp = new TcpClient();
        using var wire = await Session.OpenAsync(tcp, endpoint, name, pair, Kind.EnterWorld, build, life.Token);
        var reply = (await wire.Receive<WorldReply>(life.Token, Kind.WorldReply)).Value;
        if (reply.Result != "joined") throw new SessionError(Explain(reply.Result));
        if (reply.Build != build || reply.Initial is not {} state || !state.Valid(reply.Actor))
            throw new InvalidDataException();
        apply(reply.Actor, state);
        using var timer = new PeriodicTimer(TimeSpan.FromMilliseconds(50));
        long sequence = 0;
        bool paused = false;
        while (await timer.WaitForNextTickAsync(life.Token))
        {
            life.CancelAfter(5000);
            ++sequence;
            if (paused)
                await wire.Send(Kind.WorldPoll, new WorldPoll(sequence), life.Token);
            else
            {
                var input = controls(sequence, state.Tick);
                if (input.Sequence != sequence || input.SeenTick != state.Tick || !input.Valid())
                    throw new InvalidDataException();
                await wire.Send(Kind.Controls, input, life.Token);
            }
            var step = (await wire.Receive<WorldStep>(life.Token, Kind.WorldState)).Value;
            if (step.Sequence != sequence) throw new InvalidDataException();
            if (step.State == null)
            {
                if (step.Notice is "changed" or "expired" or "unconfirmed")
                    throw new SessionError(Explain(step.Notice));
                if (step.Notice != "paused") throw new InvalidDataException();
                if (!paused) setPaused?.Invoke(true);
                paused = true;
                continue;
            }
            if (step.Notice != null || !step.State.Valid(reply.Actor)
                || step.State.Instance != state.Instance || step.State.Scene != state.Scene
                || step.State.Tick < state.Tick || step.State.GameTimeMs < state.GameTimeMs)
                throw new InvalidDataException();
            state = step.State;
            apply(reply.Actor, state);
            if (paused) setPaused?.Invoke(false);
            paused = false;
        }
    }
}
