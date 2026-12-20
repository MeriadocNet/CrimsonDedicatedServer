using System.Buffers.Binary;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Serialization;
using Microsoft.Win32.SafeHandles;
using Org.BouncyCastle.Crypto.Parameters;
using Org.BouncyCastle.Security;
using Org.BouncyCastle.X509;

namespace CrimsonCoop.Server;

// Player profiles are opaque ciphertext. A public starter is sent only on an
// explicit first pull and never committed as that player's encrypted revision.
internal sealed record PlayerProof(string PublicKey,string Signature,string Operation,
    string? Expected,string? Digest,int Size,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] int Starter=0,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] string? Password=null);
internal sealed record SaveStatus(string Result,string? Version=null,int Size=0,string? Room=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] int? Mesh=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] bool? Full=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] string? Starter=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] string? Ticket=null);
internal sealed record SavePart(int Offset,byte[] Data);

internal static class StarterTemplate
{
    private const int Header=13, Checksum=32, MaxFile=16*1024*1024;

    // ReparsePoint covers symlinks and junctions. A hard link requires a
    // separate check on the open file, before reading any of its contents.
    [StructLayout(LayoutKind.Explicit, Size=52)]
    private struct ByHandleFileInformation
    {
        [FieldOffset(40)] internal uint NumberOfLinks;
    }

    [DllImport("kernel32.dll",SetLastError=true)]
    private static extern bool GetFileInformationByHandle(SafeFileHandle file, out ByHandleFileInformation info);

    private static void CheckPath(string path,bool directory)
    {
        if (Path.GetDirectoryName(path) is { } parent) CheckPath(parent,true);
        var flags=File.GetAttributes(path);
        if ((flags & FileAttributes.ReparsePoint)!=0 || flags.HasFlag(FileAttributes.Directory)!=directory)
            throw new InvalidDataException("Unexpected starter path.");
    }

    internal static byte[] Read(string dataRoot)
    {
        string file=Path.GetFullPath(Path.Combine(dataRoot,"Starter","4090","slot102.cds"));
        try { CheckPath(file,false); }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException) { return []; }
        using var input=File.OpenRead(file);
        if (!GetFileInformationByHandle(input.SafeFileHandle,out var info) || info.NumberOfLinks!=1 ||
            input.Length is < Header+2+Checksum or > Header+2*MaxFile+Checksum)
            throw new InvalidDataException("Invalid starter file.");
        byte[] bytes=new byte[(int)input.Length];
        input.ReadExactly(bytes);
        uint save=BinaryPrimitives.ReadUInt32LittleEndian(bytes.AsSpan(5));
        uint lobby=BinaryPrimitives.ReadUInt32LittleEndian(bytes.AsSpan(9));
        if (!bytes.AsSpan(0,5).SequenceEqual("CDST1"u8) ||
            save is 0 or > MaxFile || lobby is 0 or > MaxFile ||
            Header+save+lobby+Checksum!=bytes.Length ||
            !SHA256.HashData(bytes.AsSpan(..^Checksum)).AsSpan().SequenceEqual(bytes.AsSpan(^Checksum..)))
            throw new InvalidDataException("Invalid starter pair.");
        return bytes;
    }
}

internal sealed class PlayerSync(PlayerStore store,Pair pair,string? run,Func<bool>? worldReady=null,
                                 Func<bool>? seatsFull=null,string? dataRoot=null)
{
    private const int Chunk = 12288, Limit = 64 * 1024 * 1024;
    // Permit one simultaneous transfer per guest slot, still bounded to
    // sixteen encrypted profiles (64 MiB each) and the existing per-player lock.
    private readonly SemaphoreSlim transfers = new(Wire.MaxMembers,Wire.MaxMembers);
    private readonly string? code = run == null ? null : RoomCode(pair,run);

    // Binary input from the owning launcher, never a command-line or text value.
    internal static string ReadRoomKey(Stream source)
    {
        Span<byte> buffer=stackalloc byte[32];
        try
        {
            source.ReadExactly(buffer);
            return Convert.ToHexString(buffer);
        }
        finally { CryptographicOperations.ZeroMemory(buffer); }
    }

    internal static string RoomCode(Pair pair,string run)
    {
        const string alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
        byte[] tag = HMACSHA256.HashData(Convert.FromHexString(pair.Key),
            Encoding.ASCII.GetBytes("CrimsonCoop/room/4090/" + run));
        return new string(tag.Take(16).Select(b => alphabet[b & 31]).ToArray());
    }

    private static string? Authenticate(PlayerProof p,string nonce)
    {
        if (p.PublicKey.Length > 160 || p.Signature.Length > 112 ||
            p.Expected != null && !Wire.Hex(p.Expected)) return null;
        try
        {
            byte[] key = Convert.FromBase64String(p.PublicKey);
            if (key.Length != 91 || PublicKeyFactory.CreateKey(key) is not ECPublicKeyParameters ec ||
                ec.PublicKeyParamSet?.Id != "1.2.840.10045.3.1.7" ||
                !key.SequenceEqual(SubjectPublicKeyInfoFactory.CreateSubjectPublicKeyInfo(ec).GetDerEncoded()))
                return null;
            var data = Encoding.ASCII.GetBytes(FormattableString.Invariant(
                $"CD/2/player/4090/{nonce}/{p.Operation}/{p.Expected ?? "-"}/{p.Digest ?? "-"}/{p.Size}"));
            var signer = SignerUtilities.GetSigner("SHA-256withECDSA");
            signer.Init(false,ec);
            signer.BlockUpdate(data,0,data.Length);
            return signer.VerifySignature(Convert.FromBase64String(p.Signature))
                ? Convert.ToHexString(SHA256.HashData(key)) : null;
        }
        catch (Exception e) when (e is CryptographicException or FormatException or ArgumentException
            or IOException or SecurityUtilityException or Org.BouncyCastle.Crypto.CryptoException)
        { return null; }
    }

    internal async Task Transfer(Wire wire,string nonce,CancellationTokenSource timeout,Accounts? accounts=null,string name="")
    {
        var ct = timeout.Token;
        Task Reply(string result,string? version=null,int size=0,string? room=null,bool? full=null,string? starter=null) =>
            wire.Send(Kind.SaveStatus,new SaveStatus(result,version,size,room,
                room != null && worldReady != null ? 3 : null,full,starter),ct);
        var req = (await wire.Receive<PlayerProof>(ct,Kind.PlayerProof)).Value;
        if (req.Operation is not ("pull" or "push" or "head") ||
            (req.Starter!=0 && (req.Starter!=1 || req.Operation!="pull")) ||
            (req.Operation == "push" ? req.Size is <32 or >Limit || !Wire.Hex(req.Digest) :
             req.Size != 0 || req.Expected != null || req.Digest != null))
            throw new InvalidDataException();
        var player = Authenticate(req,nonce);
        if (player == null) { Log.Warning("Invalid player signature."); await Reply("auth"); return; }
        if (!transfers.Wait(0)) { await Reply("busy"); return; }
        try
        {
            if(accounts!=null)
            {
                var login=await accounts.Login(name,player,req.Password,req.Operation=="pull",ct);
                if(login.Status is not ("registered" or "ok")) { await Reply(login.Status); return; }
                await wire.Send(Kind.SaveStatus,new SaveStatus(login.Status=="registered"?"registered":"authenticated",Ticket:login.Ticket),ct);
            }
            using var lease = store.Acquire(player);
            timeout.CancelAfter(TimeSpan.FromSeconds(120));
            var current = store.Current(player);
            if (req.Operation != "push")
            {
                byte[] data = current != null && req.Operation == "pull" ? store.Read(player,current) : [];
                // Capacity gates only the invitation. A full room is still
                // available for save downloads, verification and uploads.
                bool full = code != null && worldReady != null && seatsFull?.Invoke() == true;
                string? room = full || worldReady?.Invoke() == false ? null : code;
                string? starter=null;
                if (req.Starter==1 && current==null && room!=null && dataRoot!=null)
                {
                    try { data=StarterTemplate.Read(dataRoot); }
                    catch (Exception e) when (e is InvalidDataException or IOException or UnauthorizedAccessException)
                    {
                        Log.Error("Cannot serve Starter/4090/slot102.cds. Check the template and file permissions.");
                        await Reply("starter");
                        return;
                    }
                    if (data.Length!=0) starter=Convert.ToHexString(SHA256.HashData(data));
                }
                await Reply("ok",current,data.Length,room,full && req.Operation == "pull" ? true : null,starter);
                for (int pos = 0; pos < data.Length; pos += Chunk)
                    await wire.Send(Kind.SavePart,new SavePart(pos,data[pos..Math.Min(pos+Chunk,data.Length)]),ct);
                return;
            }
            if (current == req.Digest) { await Reply("saved",current); return; }
            if (current != req.Expected) { await Reply("conflict"); return; }
            await Reply("send");
            var profile = new byte[req.Size];
            for (int pos = 0; pos < profile.Length; pos += Chunk)
            {
                var part = (await wire.Receive<SavePart>(ct,Kind.SavePart)).Value;
                if (part.Offset != pos || part.Data.Length != Math.Min(Chunk,profile.Length-pos))
                    throw new InvalidDataException();
                part.Data.CopyTo(profile,pos);
            }
            if (Convert.ToHexString(SHA256.HashData(profile)) != req.Digest)
                throw new InvalidDataException();
            string saved = store.Commit(player,current,profile);
            Log.Info("Committed an encrypted player checkpoint.");
            await Reply("saved",saved);
        }
        catch (InvalidOperationException) { await Reply("busy"); }
        finally { transfers.Release(); }
    }
}
