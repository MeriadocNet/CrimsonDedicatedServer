namespace CrimsonCoop;

// A camp has no player inventory or personal storage fields. Coordinates use
// camp-local grid units defined by the host until the native mapping is verified.
public enum CampOp { Donate=1, Upgrade, Assign, Unassign, Dispatch, Cancel, Place, Move, Remove }
public sealed record CampAction(Guid Request, CampOp Op, int Key, int Value=0, int X=0, int Z=0, int Rotation=0,
    int[]? Helpers=null);
public sealed record CampPoll(Guid World, long Revision, CampAction? Action=null);
public sealed record CampJob(int Worker,int Mission,long EndsAt,int[]? Helpers=null)
{
    internal IEnumerable<int> Crew()=>(Helpers??[]).Prepend(Worker);
}
public sealed record CampObject(int Id,int Kind,int X,int Z,int Rotation);
public sealed record CampState(Guid World,long Revision,int Level,Dictionary<int,int> Stock,
    Dictionary<int,int> Workers,CampJob[] Jobs,CampObject[] Buildings,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition=System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    Dictionary<int,long>? Donated=null);
public sealed record CampReply(Guid Request,string Result,long ServerTime,CampState? State);

internal sealed class CampReplica
{
    private readonly Lock gate=new();
    private CampState? view;
    private CampPoll? pending;
    private long retryAt;
    private readonly Queue<CampAction> donations=new();
    private long nextDonation;
    internal CampState? View { get { lock(gate) return view; } }
    // Fixed local ABI. No inventory records, item instances or player IDs.
    internal byte[] NativeStock(ulong epoch,bool totals=false) {
        var frame=new byte[totals?92:52];
        lock(gate){
            if(epoch==0 || view==null)return frame;
            for(int i=0;i<5;i++){
                if(!view.Stock.TryGetValue(11+i,out int amount))return new byte[frame.Length];
                BitConverter.TryWriteBytes(frame.AsSpan(32+i*4),amount);
                if(totals)BitConverter.TryWriteBytes(frame.AsSpan(52+i*8),view.Donated?.GetValueOrDefault(11+i)??0L);
            }
            BitConverter.TryWriteBytes(frame.AsSpan(),epoch);
            view.World.TryWriteBytes(frame.AsSpan(8));
            BitConverter.TryWriteBytes(frame.AsSpan(24),view.Revision);
        }
        return frame;
    }
    internal string Result { get; private set; }="";
    internal void Reset() { lock(gate){view=null;pending=null;donations.Clear();nextDonation=0;Result="";} }
    internal bool ObserveDonation(ulong sample) {
        uint resource=(uint)(sample>>32),amount=(uint)sample;
        if(resource is <12 or >14 || amount is 0 or >100000000)return false;
        lock(gate){
            if(view==null || donations.Count>=32)return false;
            donations.Enqueue(new(Guid.NewGuid(),CampOp.Donate,(int)resource,(int)amount));
            return true;
        }
    }
    internal bool Submit(CampAction action)
    {
        lock(gate) {
            if(view==null || pending!=null || action.Request==Guid.Empty)return false;
            pending=new(view.World,view.Revision,action with {Helpers=action.Helpers?.ToArray()});
            retryAt=0;
            return true;
        }
    }
    internal CampPoll Poll()
    {
        lock(gate) {
            if(pending==null && view!=null && Environment.TickCount64>=nextDonation &&
               donations.TryDequeue(out var donation)) {
                pending=new(view.World,view.Revision,donation);
                retryAt=0;
                nextDonation=Environment.TickCount64+350;
            }
            // Pin the submitted revision even when another guest's snapshot
            // arrives before the server processes this action.
            if(pending!=null && Environment.TickCount64>=retryAt){
                retryAt=Environment.TickCount64+1000;
                return pending;
            }
            return new(view?.World??Guid.Empty,view?.Revision??-1);
        }
    }
    internal void Receive(CampReply reply)
    {
        lock(gate) {
            if(reply.State is {} s) {
                if(s.World==Guid.Empty || s.Revision<0 || s.Level<1 || s.Stock.Count>64 ||
                   s.Stock.Any(p=>p.Key<=0 || p.Value is <0 or >100000000) ||
                   s.Donated is {} totals && (totals.Count>64 || totals.Any(p=>p.Value<0 || !s.Stock.ContainsKey(p.Key))) ||
                   s.Workers.Count>32 || s.Jobs.Length>32 || s.Buildings.Length>48) throw new InvalidDataException();
                if(view!=null && view.World!=s.World){pending=null;donations.Clear();}
                if(view==null || view.World!=s.World || s.Revision>view.Revision) view=s;
            }
            if(reply.Request==pending?.Action?.Request){
                Result=reply.Result;
                if(pending.Action.Op==CampOp.Donate && reply.Result is "busy" or "stale" &&
                   view!=null && pending.World==view.World) {
                    if(reply.Result=="stale")pending=pending with {Revision=view.Revision};
                    retryAt=Environment.TickCount64+350;
                } else pending=null;
            }
            if(reply.Result=="unavailable")Reset();
        }
    }
}
