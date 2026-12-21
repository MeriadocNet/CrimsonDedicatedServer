using System.Buffers.Binary;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace CrimsonCoop;

public sealed record Pilot(bool InWorld, bool Paused, uint Scene, bool HasPosition,
    float X, float Y, float Z, float Yaw, bool HasVitals, float Hp, float MaxHp)
{
    public static readonly Pilot Idle = new(false,false,0,false,0,0,0,0,false,0,0);
    public bool Valid() =>
        (!InWorld ? this == Idle :
        (HasPosition ? Math.Abs(X) <= 100000 && Math.Abs(Y) <= 100000 && Math.Abs(Z) <= 100000
                    && Math.Abs(Yaw) <= MathF.PI + 0.001f : X == 0 && Y == 0 && Z == 0 && Yaw == 0)
        && (HasVitals ? MaxHp is > 0 and <= 1000000 && Hp >= 0 && Hp <= MaxHp : MaxHp == 0 && Hp == 0));
}
public enum ItemDestination { Backpack=1, PersonalStorage=2 }
public sealed record PartyAction(Guid Request,int Character=0,int Target=0,int Item=0,int Quantity=0,ItemDestination Destination=ItemDestination.Backpack);
public sealed record BossView(uint Scene,ulong Arena,ulong Instance,long Hp,long MaxHp,int Phase,
    long ElapsedMs,long? RemainingMs,long PhaseElapsedMs,long? PhaseRemainingMs);
public sealed record PartyView(bool Admin,bool InventoryAvailable,float TimeScale,Guid Request,string Result,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] BossView? Boss=null);
public sealed record Member(int Id, string Name, Pilot Pilot,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] int? PingMs = null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] int CharacterChoice=0,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] byte? HeroRecord=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] byte ActiveHero=0);
public sealed record ChatLine(long Id, string Name, string Text);
public sealed record Marker(int Owner, string Name, uint Scene, float X, float Y, float Z, int SecondsLeft);
public sealed record Snapshot(int Self, int Capacity, Member[] Members, ChatLine[] Lines,
                              Marker? Rally, int Score, bool HostReady, Pilot? Host = null,
                              string HostState = "off",
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] byte? PlayerLink = null,
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] bool HideHost = false,
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] ulong? LinkEpoch = null,
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] int? SyncedGuests = null,
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] PartyView? Party=null,
                              [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] CampReply? Camp=null)
{
    // The monitored host character is never counted as an authenticated remote player.
    [JsonIgnore]
    public Member[] VisibleMembers => HideHost || Host is null ? Members : [.. Members, new(0,"主机角色",Host)];
}
internal sealed record Pair(int Version, string CertificateSha256, string Key)
{
    public static Pair Load(string path)
    {
        using var file = File.OpenRead(path);
        if (file.Length > 1024) throw new InvalidDataException();
        var value = JsonSerializer.Deserialize<Pair>(file, Wire.Json);
        if (value is null || value.Version != Wire.Version || !Wire.Hex(value.Key)
            || !Wire.Hex(value.CertificateSha256)) throw new InvalidDataException();
        return value;
    }
    public byte[] Proof(string nonce, string name, Kind purpose = Kind.Join, int build = 0)
    {
        // Keep the CD/2 lobby unchanged. A discovery request never authorizes entry.
        var suffix = purpose == Kind.Join ? "" : FormattableString.Invariant($"/world/1/{(byte)purpose}/{build}");
        return HMACSHA256.HashData(Convert.FromHexString(Key),
            Encoding.UTF8.GetBytes($"CD/{Version}/{CertificateSha256}/{nonce}/{name}{suffix}"));
    }
}

internal enum Kind : byte
{
    Challenge = 0, Join = 1, Accepted = 2, Leave = 3, Heartbeat = 4, Ping = 5, Pong = 6,
    Position = 0x10, State = 0x13, Rally = 0x36, Chat = 0xF1,
    CheckWorld = 0x60, EnterWorld = 0x61, WorldReply = 0x62, Controls = 0x63, WorldState = 0x64,
    WatchWorld = 0x65, HostView = 0x66, WorldPoll = 0x68,
    PlayerSave = 0x70, PlayerProof = 0x71, SaveStatus = 0x72, SavePart = 0x73
}
internal sealed record Challenge(int Version, string Nonce);
internal sealed record Join(int Version, string Name, string Proof,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] int ClientBuild = 0,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] string? Ticket=null);
internal sealed record Accepted(string Result, int Id);
internal sealed record Pulse(Guid Token);
internal sealed record Update(Pilot Pilot, string? Chat = null, bool Rally = false,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] ulong? LinkEpoch = null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] PartyAction? Action=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] byte? HeroRecord=null,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] bool FocusActive=false,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingDefault)] byte ActiveHero=0,
    [property: JsonIgnore(Condition=JsonIgnoreCondition.WhenWritingNull)] CampPoll? Camp=null)
{
    internal Kind Type => Chat != null ? Kind.Chat : Rally ? Kind.Rally :
                          Pilot.InWorld ? Kind.Position : Kind.Heartbeat;
}

internal sealed partial class Wire(Stream stream) : IDisposable
{
    public void Dispose() => stream.Dispose();
    public const int Version = 2;
    public const int MaxMembers = 16, MaxLines = 12, Header = 13, Limit = 24576;
    // CD/2 ignored the header's timestamp. These two tags, on Join and the
    // first update only, are days apart as uptime values, even across wrap.
    // Require both before sending probes or any additional member fields.
    public const uint PingHello = 0x43445254, PingConfirm = ~PingHello;
    // Accepted header advertises support for an optional per-guest epoch.
    // Old strict JSON readers must never receive the additional fields.
    public const uint CampReady=0x434D5033;
    public const uint CampDeltaReady=0x434D5034;
    public const uint LinkReady = 0x434D5333;
    // Old lobbies reject ActiveHero=3. New lobbies advertise it on the
    // first Ping and following State without changing the CD/2 JSON shape
    // or the Accepted tags used for camp and link support.
    public const uint HeroHello=0x48455233, HeroConfirm=~HeroHello;
    public const int MaxPingMs = 3000;
    public static readonly JsonSerializerOptions Json = new() {
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow,
        AllowDuplicateProperties = false, RespectNullableAnnotations = true,
        RespectRequiredConstructorParameters = true, MaxDepth = 8 };
    public static bool Hex(string? s) => s is {Length:64} && s.All(char.IsAsciiHexDigit);
    [GeneratedRegex(@"\A[\p{L}\p{Nd}_-]{1,20}\z", RegexOptions.CultureInvariant)]
    private static partial Regex ValidAlias();
    public static bool Name(string? value) => value is { Length: >0 and <=20 } && value.IsNormalized()
                                            && ValidAlias().IsMatch(value);
    public static bool Message(string? text) => text is { Length: >0 and <=120 }
        && !string.IsNullOrWhiteSpace(text) && !text.Any(char.IsControl);
    public static bool Endpoint(string input, out IPEndPoint? ep)
    {
        ep = null;
        if (string.IsNullOrEmpty(input) || input.Contains('%') || input.Any(char.IsWhiteSpace)
            || !IPEndPoint.TryParse(input, out var parsed) || parsed.Port == 0
            || parsed.Address.Equals(IPAddress.Any) || parsed.Address.Equals(IPAddress.IPv6Any)) return false;
        if (parsed.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork
            ? input.Split(':')[0] != parsed.Address.ToString() : !input.StartsWith('[')) return false;
        ep = parsed;
        return true;
    }

    // CD header layout also used by CrimsonDesertCoop. All v2 bodies are bounded UTF-8 JSON.
    private uint outgoing, incoming;
    public async Task Send<T>(Kind kind, T value, CancellationToken token, uint? timestamp = null)
    {
        byte[] body = JsonSerializer.SerializeToUtf8Bytes(value, Json);
        if (body.Length is 0 or > Limit) throw new InvalidDataException();
        var packet = new byte[Header + body.Length];
        packet[0] = 67; packet[1] = 68; packet[2] = (byte)kind;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(3), (ushort)body.Length);
        BinaryPrimitives.WriteUInt32LittleEndian(packet.AsSpan(5), outgoing++);
        BinaryPrimitives.WriteUInt32LittleEndian(packet.AsSpan(9), timestamp ?? (uint)Environment.TickCount64);
        body.CopyTo(packet, Header);
        await stream.WriteAsync(packet, token).ConfigureAwait(false);
    }
    public async Task<(Kind Type, T Value)> Receive<T>(CancellationToken token, params Kind[] allowed)
        where T:class
    {
        var frame = await ReadFrame(token, allowed);
        return (frame.Type, frame.Decode<T>());
    }
    internal readonly record struct Frame(Kind Type, uint Timestamp, byte[] Body)
    {
        internal T Decode<T>() where T:class =>
            JsonSerializer.Deserialize<T>(Body, Json) ?? throw new InvalidDataException();
    }
    internal string Failure { get; private set; } = "payload";
    internal async Task<Frame> ReadFrame(CancellationToken token, params Kind[] allowed)
    {
        byte[] header = new byte[Header];
        await stream.ReadExactlyAsync(header, token).ConfigureAwait(false);
        var kind = (Kind)header[2];
        int length = BinaryPrimitives.ReadUInt16LittleEndian(header.AsSpan(3));
        Failure = header[0]!=67 || header[1]!=68 ? "header" : length is 0 or > Limit ? "length" :
            !allowed.Contains(kind) ? "kind" : BinaryPrimitives.ReadUInt32LittleEndian(header.AsSpan(5))!=incoming ? "sequence" : "payload";
        if(Failure!="payload") throw new InvalidDataException();
        incoming++;
        byte[] body = new byte[length];
        await stream.ReadExactlyAsync(body, token).ConfigureAwait(false);
        return new(kind, BinaryPrimitives.ReadUInt32LittleEndian(header.AsSpan(9)), body);
    }
}
