using System.Security.Cryptography;
using System.Text;

namespace CrimsonCoop.Server;

// The server sees ciphertext only. Each player has immutable content-addressed
// blobs and a single HEAD file containing the current and rollback versions.
internal sealed class PlayerStore(string root)
{
    internal const int Retained = 4, MaxPlayers = 64, MaxBytes = 64 * 1024 * 1024;
    internal const long MaxTotal = 4L * 1024 * 1024 * 1024;
    private const int Line = 65; // 64 uppercase hex digits and LF
    private readonly string path = Path.GetFullPath(root);
    private static readonly Lock Gate = new();

    private static bool IsId(string? id) => id is { Length: 64 } &&
        id.All(c => c is >= '0' and <= '9' or >= 'A' and <= 'F');

    private static void RequireId(string id)
    {
        if (!IsId(id)) throw new InvalidDataException("Invalid player or revision identifier.");
    }

    private static void CheckAttributes(FileAttributes attributes, bool directory)
    {
        if ((attributes & FileAttributes.ReparsePoint) != 0)
            throw new UnauthorizedAccessException("Player storage cannot use links.");
        if (((attributes & FileAttributes.Directory) != 0) != directory)
            throw new InvalidDataException("Unexpected player storage entry.");
    }

    private static bool Exists(string file, bool directory = false)
    {
        try { CheckAttributes(File.GetAttributes(file), directory); return true; }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
    }

    private static void EnsureRoot(DirectoryInfo dir)
    {
        if (dir.Parent is {} parent) EnsureRoot(parent);
        if (Exists(dir.FullName, true)) return;
        dir.Create();
        CheckAttributes(File.GetAttributes(dir.FullName), true);
    }

    private string PlayerPath(string player)
    {
        RequireId(player);
        EnsureRoot(new DirectoryInfo(path));
        string folder = Path.Combine(path, player);
        Exists(folder, true);
        return folder;
    }

    private static FileStream Lease(string file) =>
        new(file, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose);

    // This lease can span awaits and multiple operations. The methods below do
    // not reacquire it. Gate protects short synchronous filesystem transactions.
    internal IDisposable Acquire(string player)
    {
        lock (Gate)
        {
            PlayerPath(player);
            FileStream lease;
            try { lease = Lease(Path.Combine(path, player + ".lease")); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                throw new InvalidOperationException("Player slot is unavailable.", ex);
            }
            try { Usage(player); return lease; }
            catch { lease.Dispose(); throw; }
        }
    }

    // Count unexpected files and interrupted transactions too. Never clean them
    // up as if they were disposable save versions. This root is store-only.
    private long Usage(string player)
    {
        var slots = new HashSet<string>(StringComparer.Ordinal) { player };
        long total = 0;
        foreach (var item in new DirectoryInfo(path).EnumerateFileSystemInfos())
        {
            CheckAttributes(item.Attributes, item is DirectoryInfo);
            if (item is DirectoryInfo folder)
            {
                RequireId(folder.Name);
                slots.Add(folder.Name);
                foreach (var blob in folder.EnumerateFileSystemInfos())
                {
                    CheckAttributes(blob.Attributes, false);
                    total = checked(total + ((FileInfo)blob).Length);
                }
            }
            else
            {
                if (item.Name.EndsWith(".lease", StringComparison.Ordinal) && IsId(item.Name[..^6]))
                    slots.Add(item.Name[..^6]);
                total = checked(total + ((FileInfo)item).Length);
            }
            if (slots.Count > MaxPlayers) throw new IOException("Player limit reached.");
        }
        return total;
    }

    private static string Digest(ReadOnlySpan<byte> bytes) => Convert.ToHexString(SHA256.HashData(bytes));
    private static string Blob(string folder, string id) => Path.Combine(folder, id + ".bin");

    private static byte[] Manifest(string[] ids)
    {
        string entries = string.Join('\n', ids) + "\n";
        return Encoding.ASCII.GetBytes(entries + Digest(Encoding.ASCII.GetBytes(entries)) + "\n");
    }

    private static string[] History(string folder)
    {
        string file = Path.Combine(folder, "HEAD");
        if (!Exists(file))
        {
            if (Exists(folder, true) && Directory.EnumerateFileSystemEntries(folder).Any())
                throw new InvalidDataException("Missing player history. Existing files preserved.");
            return [];
        }
        using var input = File.OpenRead(file);
        if (input.Length < 2 * Line || input.Length > (Retained + 1) * Line || input.Length % Line != 0)
            throw new InvalidDataException("Invalid player history length.");
        byte[] bytes = new byte[(int)input.Length];
        input.ReadExactly(bytes);
        var lines = Encoding.ASCII.GetString(bytes).Split('\n');
        if (lines.Length != bytes.Length / Line + 1)
            throw new InvalidDataException("Invalid player history format.");
        var ids = lines[..^2];
        if (ids.Any(id => !IsId(id)) ||
            ids.Distinct().Count() != ids.Length || !bytes.SequenceEqual(Manifest(ids)))
            throw new InvalidDataException("Invalid player history checksum.");
        return ids;
    }

    private static FileStream OpenBlob(string folder, string version)
    {
        string file = Blob(folder, version);
        if (!Exists(file)) throw new FileNotFoundException("Missing player revision.");
        var input = File.OpenRead(file);
        if (input.Length is >= 32 and <= MaxBytes) return input;
        input.Dispose();
        throw new InvalidDataException("Invalid player revision length.");
    }

    private static void Verify(string folder, string version)
    {
        using var input = OpenBlob(folder, version);
        if (Convert.ToHexString(SHA256.HashData(input)) != version)
            throw new InvalidDataException("Damaged player revision. Files preserved.");
    }

    internal string? Current(string player)
    {
        lock (Gate)
        {
            var folder = PlayerPath(player);
            var current = History(folder).FirstOrDefault();
            if (current != null) Verify(folder, current);
            return current;
        }
    }

    internal byte[] Read(string player, string version)
    {
        RequireId(version);
        lock (Gate)
        {
            var folder = PlayerPath(player);
            if (!History(folder).Contains(version)) throw new FileNotFoundException("Unknown player revision.");
            using var input = OpenBlob(folder, version);
            var data = new byte[(int)input.Length];
            input.ReadExactly(data);
            if (Digest(data) != version) throw new InvalidDataException("Damaged player revision.");
            return data;
        }
    }

    private static void Publish(string file, byte[] data, bool replace)
    {
        string temp = Path.Combine(Path.GetDirectoryName(file)!, Guid.NewGuid().ToString("N") + ".tmp");
        using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
        {
            output.Write(data);
            output.Flush(flushToDisk: true);
        }
        File.Move(temp, file, overwrite: replace);
    }

    internal static void CheckSpace(long used, int staged)
    {
        if (used < 0 || staged < 0 || used > MaxTotal - staged)
            throw new IOException("Player storage limit reached.");
    }

    internal string Commit(string player, string? expected, byte[] data)
    {
        RequireId(player);
        if (expected != null) RequireId(expected);
        if (data is not { Length: >= 32 and <= MaxBytes })
            throw new InvalidDataException("Invalid encrypted player data length.");
        var version = Digest(data);
        lock (Gate)
        {
            var folder = PlayerPath(player);
            using var transaction = Lease(Path.Combine(path, ".commit"));
            var previous = History(folder);
            string? current = previous.FirstOrDefault();
            if (current != null) Verify(folder, current);
            if (current == version) return version; // Includes retries after a lost acknowledgement.
            if (current != expected) throw new InvalidOperationException("Player revision conflict.");

            string[] history = previous.Prepend(version).Distinct().Take(Retained).ToArray();
            byte[] manifest = Manifest(history);
            var target = Blob(folder, version);
            bool reuse = Exists(target);
            if (reuse) Verify(folder, version);
            var retired = previous.Except(history).SingleOrDefault();
            if (retired != null) Verify(folder, retired);
            // Include the staging space. Only prune a verified old blob after HEAD is durable.
            CheckSpace(Usage(player), manifest.Length + (reuse ? 0 : data.Length));
            if (!Exists(folder, true)) Directory.CreateDirectory(folder);
            CheckAttributes(File.GetAttributes(folder), true);
            if (!reuse)
            {
                Publish(target, data, false);
                Verify(folder, version);
            }
            Publish(Path.Combine(folder, "HEAD"), manifest, current != null);
            if (retired != null) File.Delete(Blob(folder, retired));
            return version;
        }
    }
}
