using Org.BouncyCastle.Crypto;
using Org.BouncyCastle.Pkcs;
using Org.BouncyCastle.Tls;
using Org.BouncyCastle.Tls.Crypto;
using Org.BouncyCastle.Tls.Crypto.Impl.BC;
using System.Security.Cryptography;

namespace CrimsonCoop.Server;

// In Sandboxie the Windows TLS service cannot read the sandbox's user-key
// container. Keep the server's PKCS#12 identity inside the owning process.
internal sealed class ManagedTls
{
    private readonly AsymmetricKeyParameter signingKey;
    private readonly byte[] leaf;

    internal ManagedTls(string file,Identity identity)
    {
        var store = new Pkcs12StoreBuilder().Build();
        using var input = File.OpenRead(file);
        store.Load(input,Array.Empty<char>());
        string name = store.Aliases.Single(store.IsKeyEntry);
        leaf = store.GetCertificate(name).Certificate.GetEncoded();
        if (!leaf.AsSpan().SequenceEqual(identity.Cert.RawData))
            throw new CryptographicException("Server certificate mismatch.");
        signingKey = store.GetKey(name).Key;
    }

    private sealed class Server(BcTlsCrypto crypto,ManagedTls owner) : DefaultTlsServer(crypto)
    {
        protected override ProtocolVersion[] GetSupportedVersions() => [ProtocolVersion.TLSv12];
        protected override int[] GetSupportedCipherSuites() =>
            [CipherSuite.TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,CipherSuite.TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256];
        protected override TlsCredentialedSigner GetRsaSignerCredentials()
        {
            var chain = new Certificate(new TlsCertificate[]{crypto.CreateCertificate(owner.leaf)});
            var algorithms = m_context.SecurityParameters.ClientSigAlgs;
            var selected = algorithms?.Contains(SignatureAndHashAlgorithm.rsa_pss_rsae_sha256) == true
                ? SignatureAndHashAlgorithm.rsa_pss_rsae_sha256
                : new SignatureAndHashAlgorithm(Org.BouncyCastle.Tls.HashAlgorithm.sha256,SignatureAlgorithm.rsa);
            if (algorithms == null || !algorithms.Contains(selected))
                throw new TlsFatalAlert(AlertDescription.handshake_failure);
            return new BcDefaultTlsCredentialedSigner(new TlsCryptoParameters(m_context),crypto,
                owner.signingKey,chain,selected);
        }
    }

    internal Stream Accept(Stream transport)
    {
        var protocol = new TlsServerProtocol(transport);
        protocol.Accept(new Server(new BcTlsCrypto(),this));
        return protocol.Stream;
    }
}
