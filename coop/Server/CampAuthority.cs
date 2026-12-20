using System.Text.Json;

namespace CrimsonCoop.Server;

internal sealed record CampMission(int Seconds,int Reward,int Amount,int Level);
internal sealed record CampRecipe(int Level,Dictionary<int,int> Cost);
internal sealed record CampRules(Guid World,uint Scene,int Radius,int[] Materials,int[] Personnel,int[] Posts,
    Dictionary<int,Dictionary<int,int>> Levels,Dictionary<int,CampMission> Missions,
    Dictionary<int,CampRecipe> Structures,Dictionary<int,int>? InitialStock=null,
    bool LocalDonations=false,int MaxDonation=10000);
internal sealed record CampReceipt(string Player,CampAction Action,long Base);
internal sealed record CampFile(CampState State,int NextBuilding,CampReceipt[] Receipts);

// Optional strict mode for hosts with an independent debit adapter.
internal interface ICampDonations {
    bool Confirmed(Guid world,long revision,string player,Guid request,int item,int count);
}
internal sealed class CampAuthority
{
    private readonly Lock gate=new();
    private readonly CampRules rules;
    private readonly string file;
    private readonly Func<long> clock;
    private readonly ICampDonations? donations;
    private volatile CampFile current;
    private const int Limit=100000000;
    internal bool LocalDonations => rules.LocalDonations;
    private static bool Set(int[] keys,int max)=>keys.Length<=max && keys.All(x=>x>0) && keys.Distinct().Count()==keys.Length;
    private bool CostValid(Dictionary<int,int> cost)=>cost.Count>0 && cost.All(p=>rules.Materials.Contains(p.Key) && p.Value is >0 and <=Limit);
    internal static CampAuthority? Open(string folder) {
        var path=Path.Combine(folder,"rules.json");
        if(!File.Exists(path))return null;
        var config=JsonSerializer.Deserialize<CampRules>(File.ReadAllBytes(path),Wire.Json)??throw new InvalidDataException();
        return new(folder,config);
    }
    internal CampAuthority(string folder,CampRules config,ICampDonations? verified=null,Func<long>? time=null) {
        rules=config;donations=verified;clock=time??(()=>DateTimeOffset.UtcNow.ToUnixTimeSeconds());
        if(rules.World==Guid.Empty || rules.Scene==0 || rules.Radius is <1 or >10000 ||
           rules.MaxDonation is <1 or >Limit ||
           !Set(rules.Materials,64) || !Set(rules.Personnel,32) || !Set(rules.Posts,32) ||
           rules.Levels.Any(x=>x.Key<2 || !CostValid(x.Value)) ||
           rules.Structures.Any(x=>x.Key<=0 || x.Value.Level<1 || !CostValid(x.Value.Cost)) ||
           rules.Missions.Any(x=>x.Key<=0 || x.Value.Level<1 || x.Value.Seconds is <1 or >2592000 ||
            !rules.Materials.Contains(x.Value.Reward) || x.Value.Amount is <1 or >Limit))
            throw new InvalidDataException("Invalid camp rules");
        Directory.CreateDirectory(folder);
        file=Path.Combine(folder,"camp-"+rules.World.ToString("N")+".json");
        bool existing=File.Exists(file);
        current=existing?JsonSerializer.Deserialize<CampFile>(File.ReadAllBytes(file),Wire.Json)??throw new InvalidDataException()
            :new(new(rules.World,0,1,rules.InitialStock==null?[]:new(rules.InitialStock),[],[],[]),1,[]);
        Validate(current);
        if(LocalDonations && !Enumerable.Range(11,5).All(k=>current.State.Stock.ContainsKey(k)))
            throw new InvalidDataException("Local camp donations require five starting balances (11-15).");
        if(!existing && rules.InitialStock!=null)Commit(current);
    }
    private bool Inside(int x,int z)=>x>=-rules.Radius && x<=rules.Radius && z>=-rules.Radius && z<=rules.Radius;
    private void Validate(CampFile data) {
        var s=data.State;
        if(s.World!=rules.World || s.Revision<0 || s.Level<1 || s.Level>1 && !rules.Levels.ContainsKey(s.Level) ||
           s.Stock.Any(x=>!rules.Materials.Contains(x.Key) || x.Value is <0 or >Limit) ||
           s.Donated is {} totals && totals.Any(x=>x.Value<0 || !s.Stock.ContainsKey(x.Key)) ||
           s.Workers.Any(x=>!rules.Personnel.Contains(x.Key)||!rules.Posts.Contains(x.Value)) ||
           s.Workers.Values.Distinct().Count()!=s.Workers.Count ||
           s.Jobs.Any(x=>x.Crew().Any(k=>!rules.Personnel.Contains(k)||s.Workers.ContainsKey(k))||
               !rules.Missions.ContainsKey(x.Mission)||x.EndsAt<=0) ||
           s.Jobs.SelectMany(x=>x.Crew()).GroupBy(k=>k).Any(g=>g.Count()!=1) ||
           rules.Materials.Any(item=>!Fits(s,item,0)) ||
           s.Buildings.Length>48 || data.NextBuilding<1 || data.Receipts.Length>256 ||
           s.Buildings.Any(x=>x.Id<1 || x.Id>=data.NextBuilding || !rules.Structures.ContainsKey(x.Kind) ||
               !Inside(x.X,x.Z)||x.Rotation is <0 or >=360) ||
           s.Buildings.DistinctBy(x=>x.Id).Count()!=s.Buildings.Length ||
           s.Buildings.DistinctBy(x=>(x.X,x.Z)).Count()!=s.Buildings.Length ||
           JsonSerializer.SerializeToUtf8Bytes(s,Wire.Json).Length>6500)
            throw new InvalidDataException("Invalid camp state");
    }
    private void Commit(CampFile candidate) {
        Validate(candidate);
        string temp=file+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            using(var output=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){
                JsonSerializer.Serialize(output,candidate,Wire.Json);
                output.Flush(true);
            }
            File.Move(temp,file,true);
            current=candidate;
        } finally {if(File.Exists(temp))File.Delete(temp);}
    }
    private static bool Spend(Dictionary<int,int> stock,Dictionary<int,int> costs) {
        if(costs.Any(x=>stock.GetValueOrDefault(x.Key)<x.Value))return false;
        foreach(var x in costs)stock[x.Key]-=x.Value;
        return true;
    }
    // Reserve room for all unpaid mission rewards before accepting more donations.
    private bool Fits(CampState s,int item,int amount)=>s.Stock.GetValueOrDefault(item)+(long)amount+
        s.Jobs.Select(x=>rules.Missions[x.Mission]).Where(m=>m.Reward==item).Sum(m=>(long)m.Amount)<=Limit;
    private string Apply(string name,CampAction a,long now,long submitted) {
        var s=current.State;
        var stock=new Dictionary<int,int>(s.Stock);
        var donated=s.Donated;
        var workers=new Dictionary<int,int>(s.Workers);
        var jobs=s.Jobs.ToList();
        var buildings=s.Buildings.ToList();
        int level=s.Level,next=current.NextBuilding;
        int key=a.Key,value=a.Value;
        if(key<=0 || a.Request==Guid.Empty || a.Helpers!=null &&
            (a.Op!=CampOp.Dispatch || !Set(a.Helpers,31)||a.Helpers.Contains(key)))return "invalid";
        switch(a.Op){
            case CampOp.Donate:
                if(!rules.Materials.Contains(key)||value is <1 or >Limit || !Fits(s,key,value))return "invalid";
                if(LocalDonations){
                    if(key is <12 or >14 || value>rules.MaxDonation || a.X!=0 || a.Z!=0 || a.Rotation!=0)
                        return "invalid";
                } else if(donations?.Confirmed(s.World,s.Revision,name,a.Request,key,value)!=true)return "debit_unconfirmed";
                if(LocalDonations || donated!=null){
                    var total=donated?.GetValueOrDefault(key)??0;
                    if(total>long.MaxValue-value)return "invalid";
                    donated=new Dictionary<int,long>(donated??[]){[key]=total+value};
                }
                stock[key]=stock.GetValueOrDefault(key)+value;
                break;
            case CampOp.Upgrade:
                if(key!=level+1 || !rules.Levels.TryGetValue(key,out var cost))return "level";
                if(!Spend(stock,cost))return "insufficient";
                level=key;break;
            case CampOp.Assign:
                if(!rules.Personnel.Contains(key)||!rules.Posts.Contains(value))return "invalid";
                if(jobs.Any(x=>x.Crew().Contains(key))||workers.ContainsValue(value)||workers.ContainsKey(key))return "busy";
                workers[key]=value;break;
            case CampOp.Unassign:
                if(!workers.Remove(key))return "missing";
                break;
            case CampOp.Dispatch:
                if(!rules.Missions.TryGetValue(value,out var m)||level<m.Level)return "invalid";
                var party=new CampJob(key,value,checked(now+m.Seconds),a.Helpers?.ToArray());
                if(party.Crew().Any(k=>!rules.Personnel.Contains(k)))return "invalid";
                if(party.Crew().Any(workers.ContainsKey)||jobs.Any(x=>x.Crew().Intersect(party.Crew()).Any()))return "busy";
                if(!Fits(s,m.Reward,m.Amount))return "capacity";
                jobs.Add(party);break;
            case CampOp.Cancel:
                if(jobs.RemoveAll(x=>x.Worker==key)!=1)return "missing";
                break;
            case CampOp.Place: case CampOp.Move:
                if(!Inside(a.X,a.Z)||a.Rotation is <0 or >=360)return "bounds";
                if(buildings.Any(x=>x.X==a.X && x.Z==a.Z && (a.Op==CampOp.Place||x.Id!=key)))return "occupied";
                if(a.Op==CampOp.Place){
                    if(!rules.Structures.TryGetValue(key,out var recipe)||level<recipe.Level)return "level";
                    if(buildings.Count>=48 || next==int.MaxValue)return "capacity";
                    if(!Spend(stock,recipe.Cost))return "insufficient";
                    buildings.Add(new(next++,key,a.X,a.Z,a.Rotation));
                }else{
                    int i=buildings.FindIndex(x=>x.Id==key);
                    if(i<0)return "missing";
                    buildings[i]=buildings[i] with {X=a.X,Z=a.Z,Rotation=a.Rotation};
                }
                break;
            case CampOp.Remove:
                if(buildings.RemoveAll(x=>x.Id==key)!=1)return "missing";
                break;
            default:return "invalid";
        }
        Commit(new(new(s.World,checked(s.Revision+1),level,stock,workers,jobs.ToArray(),buildings.ToArray(),donated),next,
            current.Receipts.Append(new CampReceipt(name,a,submitted)).TakeLast(256).ToArray()));
        Log.Info($"Camp revision={current.State.Revision} <{name}> {a.Op} key={key}"+
            (a.Op==CampOp.Donate?$" delta={value} balance={stock[key]}"+(donated!=null?$" total={donated[key]}":""):""));
        return "ok";
    }
    private void Advance(long now) {
        var s=current.State;
        if(!s.Jobs.Any(x=>x.EndsAt<=now))return;
        var stock=new Dictionary<int,int>(s.Stock);
        foreach(var job in s.Jobs.Where(x=>x.EndsAt<=now)){
            var mission=rules.Missions[job.Mission];
            stock[mission.Reward]=checked(stock.GetValueOrDefault(mission.Reward)+mission.Amount);
        }
        Commit(current with {State=s with {Revision=checked(s.Revision+1),Stock=stock,Jobs=s.Jobs.Where(x=>x.EndsAt>now).ToArray()}});
        Log.Info($"Camp revision={current.State.Revision} dispatch completed");
    }
    internal void Tick() {lock(gate) Advance(clock());}
    internal CampReply? Sync(string name,uint scene,CampPoll poll) {
        // Published snapshots are never mutated. Other guests can keep
        // receiving movement updates while a durable commit is in flight.
        var observed=current.State;
        if(poll.Action==null && scene==rules.Scene && observed.World==poll.World &&
           observed.Revision==poll.Revision && observed.Jobs.Length==0)return null;
        lock(gate){
            long now=clock();
            var id=poll.Action?.Request??Guid.Empty;
            if(scene!=rules.Scene)return new(id,"unavailable",now,null);
            Advance(now);
            var s=current.State;
            bool stale=poll.World!=s.World || poll.Revision!=s.Revision;
            if(poll.Action is not {} action)return stale?new(id,"snapshot",now,s):null;
            var old=current.Receipts.LastOrDefault(r=>r.Action.Request==id && StringComparer.OrdinalIgnoreCase.Equals(r.Player,name));
            string result=poll.World!=s.World?"world_changed":old!=null?
                (old.Action with {Helpers=null})==(action with {Helpers=null}) &&
                (old.Action.Helpers??[]).SequenceEqual(action.Helpers??[]) && old.Base==poll.Revision?"duplicate":"conflict":
                LocalDonations && action.Op==CampOp.Donate?
                    // Commutative increments can share a base revision. Never
                    // rebase an old request after its receipt could be evicted.
                    poll.Revision<0 || poll.Revision>s.Revision || s.Revision-poll.Revision>=256?
                        "expired":Apply(name,action,now,poll.Revision):
                stale?"stale":Apply(name,action,now,poll.Revision);
            return new(id,result,now,current.State);
        }
    }
}
