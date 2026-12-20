using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;

namespace CrimsonCoop.Server;

// Read-only view of Plugin.cpp's HostPage. Only the launcher's sample can
// establish the running game, save ownership and scene for this run.
internal sealed class HostFeed : IDisposable
{
    private const int InputSize = 36, SlotSize = 56, Header = 104, Size = Header + Wire.MaxMembers * SlotSize;
    private readonly MemoryMappedFile mapping;
    private readonly MemoryMappedViewAccessor view;
    internal volatile HostSample Baseline = new("off",false,false);

    [DllImport("kernel32.dll", EntryPoint = "GetTickCount64")]
    internal static extern ulong Tick();

    private HostFeed(string run)
    {
        mapping = MemoryMappedFile.CreateNew(@"Local\CrimsonCoopWorld-" + run, Size);
        try { view = mapping.CreateViewAccessor(0,Size,MemoryMappedFileAccess.Read); }
        catch { mapping.Dispose(); throw; }
    }

    internal static HostFeed? Open(bool players, string? run)
    {
        if (!players || !Guid.TryParseExact(run,"N",out var id)) return null;
        try { return new HostFeed(id.ToString("N")); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // Never attach to a mapping left by a different process or run.
            Log.Warning("Player link unavailable. Using the launcher host sample.");
            return null;
        }
    }

    public void Dispose()
    {
        view.Dispose();
        mapping.Dispose();
    }

    // The host writer uses Pack(sample,true) with no key events. CDMP link
    // diagnostics are outside these inputs, unlike the client-side UI pipe.
    private static Pilot? Decode(ReadOnlySpan<byte> part)
    {
        int flags = part[2];
        if (part[0] != 3 || part[1] != 1 || flags > 15 || part[3] != 0 || BitConverter.ToUInt32(part[32..]) != 0)
            return null;
        var pilot = new Pilot((flags&1)!=0,(flags&2)!=0,BitConverter.ToUInt32(part[4..]),(flags&4)!=0,
            BitConverter.ToSingle(part[8..]), BitConverter.ToSingle(part[12..]), BitConverter.ToSingle(part[16..]),
            BitConverter.ToSingle(part[20..]),(flags&8)!=0,BitConverter.ToSingle(part[24..]),BitConverter.ToSingle(part[28..]));
        return pilot.Valid() ? pilot : null;
    }

    internal HostSample Read()
    {
        var source = Baseline;
        if (source is not { State:"field_bound", Ready:true, Persistent:true, Build:4090, Tick:>0, Pid:>0,
                            Actor:{ InWorld:true } original } || !original.Valid() || source.Instance == Guid.Empty)
            return source;

        // An odd guard denotes a write in progress. Never spin or block the
        // connection on the game thread if this sample overlaps a write.
        int before = view.ReadInt32(0);
        if (before == 0 || (before & 1) != 0) return source;
        Thread.MemoryBarrier();
        byte[] page = new byte[Size];
        int count = view.ReadArray(0,page,0,page.Length);
        Thread.MemoryBarrier();
        if (view.ReadInt32(0) != before || count != Size || BitConverter.ToInt32(page,0) != before ||
            BitConverter.ToInt32(page,4) != source.Pid) return source;
        ulong at = BitConverter.ToUInt64(page,8), now = Tick();
        if (at == 0 || at > now || now - at >= 500) return source; // ten publication intervals

        int status = BitConverter.ToInt32(page,16), ping = BitConverter.ToInt32(page,20);
        var actor = Decode(page.AsSpan(24,InputSize));
        var guest = Decode(page.AsSpan(60,InputSize));
        if (actor is not { InWorld:true } || actor.Scene != original.Scene || guest == null) return source;

        // CWM1 appends sixteen fixed slots to the legacy page. Never substitute
        // a lobby count or another guest's acknowledgement for a missing slot.
        var format = BitConverter.ToUInt32(page,96);
        if (format == 0)
            return Consistent(status,ping,guest)
                ? source with { Actor=actor, Running=source.Running && !actor.Paused, PlayerLink=(byte)status }
                : source;
        if (format != 0x314d5743 || BitConverter.ToUInt32(page,100) != 0 ||
            status != 0 || ping != -1 || guest != Pilot.Idle) return source;
        var links = new GuestLink[Wire.MaxMembers];
        for (int i = 0; i < links.Length; ++i)
        {
            var slot = page.AsSpan(Header + SlotSize*i,SlotSize);
            ulong epoch = BitConverter.ToUInt64(slot);
            int state = BitConverter.ToInt32(slot[8..]), ms = BitConverter.ToInt32(slot[12..]);
            var pilot = Decode(slot.Slice(16,InputSize));
            uint remaining = BitConverter.ToUInt32(slot[52..]);
            if (epoch == 0 || pilot == null || !Consistent(state,ms,pilot) ||
                (state == 6 ? remaining > 1500 || remaining <= now-at : remaining != 0)) continue;
            links[i] = new(epoch,(byte)state);
            // A reused epoch cannot identify which channel was confirmed.
            // Keep the rejected epoch so a third copy cannot count either.
            for (int j = 0; j < i; ++j)
                if (links[j].Epoch == epoch) links[i] = links[j] = new(epoch,7);
        }
        byte overall = 1;
        foreach (var link in links)
        {
            if (link.Status == 6) { overall = 6; break; }
            if (link.Status > overall) overall = link.Status;
        }
        return source with { Actor=actor, Running=source.Running && !actor.Paused, PlayerLink=overall, Guests=links };

        // Match WorldLink.cpp. Seeing a peer or sharing a scene alone must
        // never be counted as a bidirectional acknowledgement.
        bool Consistent(int status,int ping,Pilot guest) => ping is >= -1 and < 1500 && status switch
        {
            0 or 1 or 7 => guest == Pilot.Idle && ping == -1,
            2 => true,
            3 => actor.Paused || guest.Paused,
            4 => guest.InWorld && guest.Scene != actor.Scene,
            5 or 6 => actor.HasPosition && guest.InWorld && guest.HasPosition && guest.Scene == actor.Scene
                && !actor.Paused && !guest.Paused && source.Running && !original.Paused && (ping >= 0) == (status == 6),
            _ => false
        };
    }
}
