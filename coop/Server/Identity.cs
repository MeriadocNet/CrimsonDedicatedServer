using System.Net;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;

namespace CrimsonCoop.Server;

internal sealed record Settings(string BindAddress = "127.0.0.1", int Port = 31337, int Capacity = Wire.MaxMembers,
                                bool OpenJoin = false)
{
    public IPEndPoint Listen()
    {
        if (Port is >= 1 and <= IPEndPoint.MaxPort && Capacity is >= 2 and <= Wire.MaxMembers &&
            !string.IsNullOrEmpty(BindAddress))
        {
            // Only the listener accepts an explicit IPv4 wildcard. Client
            // destinations continue to use Wire.Endpoint without exceptions.
            if (BindAddress == "0.0.0.0") return new IPEndPoint(IPAddress.Any, Port);
            if (Wire.Endpoint(BindAddress.Contains(':') ? $"[{BindAddress}]:{Port}" : $"{BindAddress}:{Port}",
                    out var endpoint) && endpoint != null) return endpoint;
        }
        throw new InvalidDataException("请检查 server.json 中的本机 IP、端口与人数");
    }
    internal static Settings Init(string dir)
    {
        string path = Path.Combine(dir,"server.json");
        // Older configurations without OpenJoin must remain paired-only.
        if (!File.Exists(path))
            File.WriteAllText(path, JsonSerializer.Serialize(new Settings(OpenJoin:true),new JsonSerializerOptions{WriteIndented=true}));
        var settings = JsonSerializer.Deserialize<Settings>(File.ReadAllBytes(path), Wire.Json)
            ?? throw new InvalidDataException();
        settings.Listen();
        return settings;
    }
}

internal sealed class Identity(X509Certificate2 cert, Pair pair, bool hasPair) : IDisposable
{
    public X509Certificate2 Cert {get;} = cert;
    public Pair Pair {get;} = pair;
    public Pair? ClientPair => hasPair ? Pair : null;
    public void Dispose() => Cert.Dispose();
    private static Pair NewPair(X509Certificate2 leaf) => new(Wire.Version,
        leaf.GetCertHashString(HashAlgorithmName.SHA256),Convert.ToHexString(RandomNumberGenerator.GetBytes(32)));

    internal static Identity Open(string dir, bool openJoin=false)
    {
        string path = Path.Combine(dir,"private");
        using var current = WindowsIdentity.GetCurrent();
        var sid = current.User ?? throw new UnauthorizedAccessException();
        if (!Directory.Exists(path))
        {
            var acl = new DirectorySecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl,
                InheritanceFlags.ContainerInherit|InheritanceFlags.ObjectInherit,
                PropagationFlags.None, AccessControlType.Allow));
            var temp = new DirectoryInfo(Path.Combine(dir, ".new-" + Guid.NewGuid().ToString("N")));
            temp.Create(acl);
            using var rsa = RSA.Create(3072);
            var req = new CertificateRequest("CN=CrimsonCoop",rsa,HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1);
            req.CertificateExtensions.Add(new X509BasicConstraintsExtension(false,false,0,true));
            req.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.DigitalSignature |
                X509KeyUsageFlags.KeyEncipherment,true));
            req.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(
                new OidCollection { new("1.3.6.1.5.5.7.3.1") },false));
            var now = DateTimeOffset.UtcNow;
            using var identity = req.CreateSelfSigned(now.AddMinutes(-5), now.AddYears(2));
            File.WriteAllBytes(Path.Combine(temp.FullName,"server.pfx"),identity.Export(X509ContentType.Pkcs12));
            if (!openJoin)
                File.WriteAllBytes(Path.Combine(temp.FullName,"coop.pair"),JsonSerializer.SerializeToUtf8Bytes(NewPair(identity)));
            Directory.Move(temp.FullName,path);
        }
        var privateDir = new DirectoryInfo(path);
        if (privateDir.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new UnauthorizedAccessException();
        var security = privateDir.GetAccessControl();
        if (!security.AreAccessRulesProtected || security.GetAccessRules(true,true,typeof(SecurityIdentifier))
            .OfType<FileSystemAccessRule>().Any(r => r.AccessControlType == AccessControlType.Allow &&
            !r.IdentityReference.Equals(sid) && r.IdentityReference.Value != "S-1-5-18"))
            throw new UnauthorizedAccessException();
        foreach(var entry in privateDir.EnumerateFiles())
            if (entry.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new UnauthorizedAccessException();
        // Existing paired hosts keep their original proof. A TLS-only host
        // stays TLS-only even when open join is disabled on a later run.
        Pair? pair;
        try { pair=Pair.Load(Path.Combine(path,"coop.pair")); }
        catch (FileNotFoundException) { pair=null; }
        var cert = X509CertificateLoader.LoadPkcs12FromFile(Path.Combine(path,"server.pfx"),null,
            X509KeyStorageFlags.UserKeySet);
        if (!cert.HasPrivateKey || DateTime.Now < cert.NotBefore || DateTime.Now >= cert.NotAfter ||
            pair!=null && cert.GetCertHashString(HashAlgorithmName.SHA256) != pair.CertificateSha256)
        {
            cert.Dispose();
            throw new CryptographicException();
        }
        return new Identity(cert,pair ?? NewPair(cert),pair!=null);
    }
}
