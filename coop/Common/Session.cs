using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;

namespace CrimsonCoop;

internal sealed class SessionError(string message) : Exception(message);

// One connection, one trust policy. A launcher's fixed pin is mandatory when
// supplied. Only independent panel sessions may learn a pin on first use.
internal sealed class ClientAccess
{
    private readonly Pair? pair;
    private readonly byte[]? expected;
    private readonly string? cache;
    internal bool Open => pair == null;

    private ClientAccess(Pair? pair, byte[]? expected, string? cache)
        => (this.pair,this.expected,this.cache) = (pair,expected,cache);

    internal static ClientAccess Paired(Pair pair)
        => new(pair, Convert.FromHexString(pair.CertificateSha256), null);

    private static byte[] ParsePin(string value)
    {
        if (!Wire.Hex(value) || value.Any(char.IsAsciiLetterLower))
            throw new SessionError("服务器证书指纹无效，请核对启动信息");
        return Convert.FromHexString(value);
    }

    internal static Task<string?>? Grant;
    internal static ClientAccess Pinned(string pin) => new(null,ParsePin(pin),null);

    internal static ClientAccess FirstUse(string normalizedAddress, string directory)
    {
        // Key by the original name and port, never by a DNS result.
        if (string.IsNullOrEmpty(normalizedAddress) || normalizedAddress.Any(c => !char.IsAscii(c)))
            throw new SessionError("服务器地址无效");
        string key=Convert.ToHexString(SHA256.HashData(Encoding.ASCII.GetBytes(normalizedAddress.ToLowerInvariant())));
        string path=Path.Combine(directory,key+".sha256");
        try { return new(null,ReadPin(path),path); }
        catch (FileNotFoundException) { return new(null,null,path); }
        catch (DirectoryNotFoundException) { return new(null,null,path); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        { throw new SessionError("无法读取服务器证书记录"); }
    }

    private static byte[] ReadPin(string path)
    {
        if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
            throw new SessionError("服务器证书记录路径异常");
        using var file=File.OpenRead(path);
        if (file.Length!=64) throw new SessionError("服务器证书记录无效");
        Span<byte> bytes=stackalloc byte[64];
        file.ReadExactly(bytes);
        return ParsePin(Encoding.ASCII.GetString(bytes));
    }

    internal bool Matches(byte[] hash) => hash.Length==32 &&
        (expected==null || CryptographicOperations.FixedTimeEquals(expected,hash));

    // Called only after an authenticated TLS handshake and a valid CD/2
    // challenge. Concurrent first connections must agree on the same leaf.
    internal string Proof(byte[] hash, Challenge challenge, string name, Kind purpose, int build)
    {
        if (challenge.Version != Wire.Version || !Wire.Hex(challenge.Nonce))
            throw new SessionError("联机协议版本不匹配");
        if (!Matches(hash)) throw new SessionError("服务器证书已变化，已拒绝连接");
        if (pair != null) return Convert.ToHexString(pair.Proof(challenge.Nonce,name,purpose,build));
        if (purpose is not (Kind.Join or Kind.CheckWorld or Kind.WatchWorld) || build != 0)
            throw new SessionError("此连接不支持该操作");
        if (cache!=null)
        {
            try
            {
                if (expected==null)
                {
                    var directory=Directory.CreateDirectory(Path.GetDirectoryName(cache)!);
                    if (directory.Attributes.HasFlag(FileAttributes.ReparsePoint))
                        throw new SessionError("服务器证书目录异常");
                    string temp=cache+"."+Guid.NewGuid().ToString("N")+".tmp";
                    try
                    {
                        using (var file=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                        {
                            file.Write(Encoding.ASCII.GetBytes(Convert.ToHexString(hash)));
                            file.Flush(true);
                        }
                        try { File.Move(temp,cache); }
                        catch (IOException) when (File.Exists(cache)) { /* check winner below */ }
                    }
                    finally { File.Delete(temp); }
                }
                if (!CryptographicOperations.FixedTimeEquals(ReadPin(cache),hash))
                    throw new SessionError("服务器证书已变化，已拒绝连接");
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            { throw new SessionError("无法保存或验证服务器证书记录"); }
        }
        return "OPEN";
    }
}

internal static class Session
{
    // One instance per connection. Only the reader advances negotiation.
    // The sender may continue reporting positions while it awaits confirmation.
    internal sealed class HeroSupport
    {
        private bool hello;
        private volatile bool confirmed;
        internal void Observe(Wire.Frame frame)
        {
            if (confirmed) return;
            if (hello && frame.Type==Kind.State && frame.Timestamp==Wire.HeroConfirm) confirmed=true;
            hello=frame.Type==Kind.Ping && frame.Timestamp==Wire.HeroHello;
        }

        internal Update ForServer(Update value) =>
            value.ActiveHero==3 && !confirmed ? value with { ActiveHero=0 } : value;
    }

    internal static Task<Wire> OpenAsync(TcpClient tcp, string endpoint, string name, Pair pair,
        Kind purpose, int build, CancellationToken token)
        => OpenAsync(tcp,endpoint,name,ClientAccess.Paired(pair),purpose,build,token);

    internal static async Task<Wire> OpenAsync(TcpClient tcp, string endpoint, string name, ClientAccess access,
        Kind purpose, int build, CancellationToken token)
    {
        if (!Wire.Endpoint(endpoint, out var ep) || ep is null || !Wire.Name(name)
            || purpose is not (Kind.Join or Kind.CheckWorld or Kind.EnterWorld or Kind.WatchWorld))
            throw new SessionError("请检查 IP、端口和昵称");
        tcp.NoDelay = true;
        await tcp.ConnectAsync(ep, token);
        return await HandshakeAsync(tcp.GetStream(),name,access,purpose,build,token);
    }

    internal static async Task<Wire> HandshakeAsync(Stream transport, string name, ClientAccess access,
        Kind purpose, int build, CancellationToken token)
    {
        byte[]? hash=null;
        var tls = new SslStream(transport, false, (_, cert, _, _) =>
        {
            if (cert is not X509Certificate2 leaf || DateTime.Now < leaf.NotBefore || DateTime.Now >= leaf.NotAfter)
                return false;
            hash=leaf.GetCertHash(HashAlgorithmName.SHA256);
            return access.Matches(hash);
        });
        try
        {
            await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions {
                TargetHost = "CrimsonCoop", AllowRenegotiation = false,
                EnabledSslProtocols = SslProtocols.Tls12 | SslProtocols.Tls13
            }, token);
            if (hash==null) throw new AuthenticationException();
            var wire = new Wire(tls);
            var challenge = (await wire.Receive<Challenge>(token, Kind.Challenge)).Value;
            token.ThrowIfCancellationRequested();
            var proof=access.Proof(hash,challenge,name,purpose,build);
            await wire.Send(purpose, new Join(Wire.Version, name,proof, build, purpose==Kind.Join && ClientAccess.Grant is {} grant ? await grant.WaitAsync(token) : null), token,
                purpose == Kind.Join ? Wire.PingHello : null);
            return wire;
        }
        catch (AuthenticationException) when (access.Open && hash!=null && !access.Matches(hash))
        {
            tls.Dispose();
            throw new SessionError("服务器证书已变化，已拒绝连接");
        }
        catch { tls.Dispose(); throw; }
    }

    public static Task Run(string endpoint, string name, Pair pair,
        Func<Update> update, Action<Snapshot> receive, CancellationToken stop)
        => Run(endpoint,name,ClientAccess.Paired(pair),update,receive,stop);

    public static async Task Run(string endpoint, string name, ClientAccess access,
        Func<Update> update, Action<Snapshot> receive, CancellationToken stop)
    {
        using var tcp = new TcpClient();
        using var life = CancellationTokenSource.CreateLinkedTokenSource(stop);
        life.CancelAfter(10000);
        using var wire = await OpenAsync(tcp,endpoint,name,access,Kind.Join,0,life.Token);
        var accepted = await wire.ReadFrame(life.Token, Kind.Accepted);
        var reply = accepted.Decode<Accepted>();
        bool supportsCamp = accepted.Timestamp is Wire.CampReady or Wire.CampDeltaReady;
        bool supportsEpoch = accepted.Timestamp==Wire.LinkReady || supportsCamp;
        if (reply.Result != "ok") throw new SessionError(reply.Result switch {
            "world_only" => "此服务只接受共享存档请求，请使用“检查世界”",
            "full" => "服务器人数已满", "name" => "昵称无效或已被使用",
            "version" => "请更新客户端", _ => access.Open ? "服务器未开放直连或拒绝加入" : "配对密钥不匹配" });
        using var writer = new SemaphoreSlim(1,1);
        var heroes = new HeroSupport();
        var outgoing = Send();
        var incoming = Read();
        try { await await Task.WhenAny(incoming, outgoing); }
        finally { life.Cancel(); await Task.WhenAll(incoming, outgoing).ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing); }

        // Pongs share the TLS writer and sequence with updates, but do not
        // wait for the next 50 ms simulation tick or consume a queued action.
        async Task Write<T>(Kind kind, T value, uint? stamp = null)
        {
            await writer.WaitAsync(life.Token);
            try { await wire.Send(kind, value, life.Token, stamp); }
            finally { writer.Release(); }
        }
        async Task Send()
        {
            using var frames = new PeriodicTimer(TimeSpan.FromMilliseconds(50));
            uint? stamp = Wire.PingConfirm;
            do {
                var state = heroes.ForServer(update());
                if (!supportsCamp && state.Camp!=null) state=state with {Camp=null};
                if (!supportsEpoch && state.LinkEpoch != null) state = state with { LinkEpoch = null };
                await Write(state.Type, state, stamp);
                stamp = null;
            } while (await frames.WaitForNextTickAsync(life.Token));
        }
        async Task Read()
        {
            ChatLine[] history = [];
            life.CancelAfter(8000);
            while (true)
            {
                var frame = await wire.ReadFrame(life.Token, Kind.State, Kind.Ping);
                if (frame.Type == Kind.Ping)
                {
                    await Write(Kind.Pong, frame.Decode<Pulse>());
                    if (supportsEpoch) heroes.Observe(frame);
                    continue;
                }
                var s = frame.Decode<Snapshot>();
                if (s.Self != reply.Id || s.Capacity is < 2 or > Wire.MaxMembers ||
                    s.PlayerLink is > 7 || s.HideHost && s.Host != null ||
                    s.SyncedGuests is < 0 or > Wire.MaxMembers ||
                    (s.SyncedGuests != null && (!supportsEpoch || s.LinkEpoch == null ||
                        s.SyncedGuests > 0 && !s.HostReady)) ||
                    s.PlayerLink == 6 && (s.LinkEpoch == 0 || s.SyncedGuests == 0) ||
                    s.PlayerLink == 6 && (!s.HostReady || !s.HideHost && s.Host is not { HasPosition:true, Paused:false }) ||
                    (s.Host is {} host && (!s.HostReady || !host.InWorld || !host.Valid())) ||
                    s.Members.Length > s.Capacity || s.Lines.Length > Wire.MaxLines ||
                    s.Members.Count(m => m?.Id == reply.Id) != 1 ||
                    s.Members.Any(m => m is null || m.Id <= 0 || !Wire.Name(m.Name) || !m.Pilot.Valid()
                        || m.ActiveHero>3 || m.HeroRecord is >31 || m.PingMs is < 0 or > Wire.MaxPingMs) ||
                    s.Lines.Any(l => l is null || !Wire.Name(l.Name) || !Wire.Message(l.Text)) ||
                    s.Members.Select(m => m.Id).Distinct().Count() != s.Members.Length ||
                    (s.Rally is {} marker && (!Wire.Name(marker.Name) || marker.SecondsLeft is <1 or >90 ||
                     Math.Abs(marker.X)>100000 || Math.Abs(marker.Y)>100000 || Math.Abs(marker.Z)>100000)))
                    throw new InvalidDataException();
                if (supportsEpoch) heroes.Observe(frame);
                if (s.Lines.Length > 0) history = history.Concat(s.Lines).TakeLast(Wire.MaxLines).ToArray();
                receive(s with { Lines = history });
                life.CancelAfter(8000);
            }
        }
    }
}
