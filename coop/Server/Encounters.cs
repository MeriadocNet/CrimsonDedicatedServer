using System.Diagnostics;
namespace CrimsonCoop.Server;

// These callbacks accept confirmed game-side observations, never an HP value,
// item receipt or map coordinate supplied by another lobby member.
internal sealed class Encounters(Func<long>? monotonic=null)
{
    private readonly Func<long> clock=monotonic ?? (()=>Environment.TickCount64);
    internal readonly record struct Zone(uint Scene,ulong Arena);
    private sealed class Fight(long hp,long started,long? limit)
    {
        public long Hp=hp;
        public long MaxHp=hp;
        public readonly long Started=started;
        public readonly long? Limit=limit;
        public int Phase=1;
        public long PhaseStarted=started;
        public long? PhaseLimit;
        public long? Finished;
        public bool Expired(long now)=>Limit.HasValue && now-Started>=Limit.Value;
        public Dictionary<int,long> Serial=new();
    }
    private readonly Dictionary<(Zone,ulong),Fight> fights=[];
    private readonly Dictionary<int,(uint Scene,long Until)> focus=[];
    private readonly Dictionary<int,Zone> arenas=[];
    public void Enter(int actor,Zone area)
    {
        if(area.Arena==0) arenas.Remove(actor);
        else arenas[actor]=area;
    }
    public void Remove(int actor)
    {
        focus.Remove(actor);
        arenas.Remove(actor);
        foreach(var fight in fights.Values) fight.Serial.Remove(actor);
    }
    public void Focus(int caster,uint scene,bool active,long now)
    {
        // Refresh from the active skill; a missing end event expires automatically.
        if(active) focus[caster]=(scene,now+750);
        else focus.Remove(caster);
    }
    public bool HasFocus(long now) => focus.Count>0 && focus.Values.Any(skill=>skill.Until>now);
    public float TimeScale(Pilot subject,IReadOnlyDictionary<int,Pilot> actors,long now)
    {
        if(!Alive(subject)) return 1;
        foreach(var (id,skill) in focus)
        {
            if(skill.Until<=now || skill.Scene!=subject.Scene || !actors.TryGetValue(id,out var source)
                || !Alive(source) || source.Scene!=skill.Scene) continue;
            float x=source.X-subject.X,y=source.Y-subject.Y,z=source.Z-subject.Z;
            if(x*x+y*y+z*z<=400) return .5f;
        }
        return 1;
    }
    private static bool Alive(Pilot p)=>p.Valid() && p.InWorld && !p.Paused && p.HasPosition && (!p.HasVitals || p.Hp>0);
    public bool Start(Zone area,ulong instance,long hp,long? durationMs=null,long? phaseMs=null)
    {
        if(area.Arena==0 || instance==0 || hp<=0 || durationMs is <=0 || phaseMs is <=0 ||
            fights.Count>=128 || fights.Keys.Any(k=>k.Item1==area) ||
            !fights.TryAdd((area,instance),new(hp,clock(),durationMs){PhaseLimit=phaseMs})) return false;
        Log.Info($"Boss started scene={area.Scene} arena={area.Arena} boss={instance} HP={hp}");
        return true;
    }
    public bool Advance(Zone area,ulong instance,int phase,long? durationMs=null,long? newHealthPool=null)
    {
        var now=clock();
        if(!fights.TryGetValue((area,instance),out var f) || f.Expired(now) ||
           phase<=f.Phase || durationMs is <=0 || newHealthPool is <=0 ||
           (f.Hp==0 && !newHealthPool.HasValue)) return false;
        // A confirmed stage change may supply a separate health pool. Keep
        // the challenge clock and per-player damage sequence across stages.
        if(newHealthPool is long pool) {
            f.MaxHp=f.Hp=pool;
            f.Finished=null;
        }
        f.Phase=phase;
        f.PhaseStarted=now;
        f.PhaseLimit=durationMs;
        Log.Info($"Boss phase arena={area.Arena} boss={instance} phase={phase}");
        return true;
    }
    public BossView? Snapshot(int actor,uint scene)
    {
        if(!arenas.TryGetValue(actor,out var area) || area.Scene!=scene) return null;
        foreach(var ((zone,instance),f) in fights)
        {
            if(zone!=area) continue;
            long elapsed=Math.Clamp((f.Finished ?? clock())-f.Started,0,f.Limit??long.MaxValue);
            long phase=Math.Max(0,elapsed-(f.PhaseStarted-f.Started));
            long? remaining=f.Limit-elapsed;
            long? phaseRemaining=f.PhaseLimit.HasValue
                ? Math.Min(remaining??long.MaxValue,Math.Max(0,f.PhaseLimit.Value-phase)) : null;
            return new(scene,area.Arena,instance,f.Hp,f.MaxHp,f.Phase,elapsed,remaining,phase,phaseRemaining);
        }
        return null;
    }
    public void End(Zone area,ulong instance)
    {
        if(fights.Remove((area,instance))) Log.Info($"Boss ended arena={area.Arena} boss={instance}");
    }
    public long? Hp(int actor,uint scene,ulong instance)
        => arenas.TryGetValue(actor,out var area) && area.Scene==scene && fights.TryGetValue((area,instance),out var f)
            ? f.Hp : null;
    public bool Hit(int actor,uint scene,ulong instance,long serial,long damage,int? phase=null)
    {
        if(damage<=0 || !arenas.TryGetValue(actor,out var area) || area.Scene!=scene ||
           !fights.TryGetValue((area,instance),out var f) || f.Hp<=0 || f.Expired(clock()) ||
           (phase.HasValue && phase!=f.Phase) || serial<=f.Serial.GetValueOrDefault(actor))
            return false;
        f.Serial[actor]=serial;
        f.Hp=Math.Max(0,f.Hp-damage);
        if(f.Hp==0) f.Finished=clock();
        Log.Info($"Boss hit arena={area.Arena} boss={instance} player={actor} damage={damage} HP={f.Hp}");
        return true;
    }
}

// The local game adapter must supply an inventory receipt before success can be logged.
internal sealed record Grant(Guid Request,int Target,int Item,int Count,ItemDestination Destination);
internal interface IGameActions
{
    Grant? GiveItem(Grant order);
    bool SwitchCharacter(int actor,int character);
    bool ConfirmMapTravel(int actor,uint scene,float x,float z,out float ground);
}
