using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace CrimsonCoop.Server;

// Passwords are additional to the signed, machine-bound save identity.
internal sealed class Accounts
{
    private sealed record Account(string Name,string Owner,byte[] Salt,byte[] Verifier,bool Admin=false,bool Banned=false);
    private readonly string file;
    private readonly Lock gate=new();
    private Dictionary<string,Account> rows=new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string,(string Hash,long Until)> grants=new(StringComparer.OrdinalIgnoreCase);
    private readonly SemaphoreSlim workers=new(2);
    internal Accounts(string folder)
    {
        Directory.CreateDirectory(folder);
        file=Path.Combine(folder,"accounts.json");
        if(!File.Exists(file)) return;
        foreach(var a in JsonSerializer.Deserialize<Account[]>(File.ReadAllBytes(file)) ?? throw new InvalidDataException())
        {
            if(!Wire.Name(a.Name)||!Wire.Hex(a.Owner)||a.Salt.Length!=16||a.Verifier.Length!=32||
                rows.Values.Any(r=>r.Owner==a.Owner)) throw new InvalidDataException();
            rows.Add(a.Name,a);
        }
    }

    private void Commit(Account a)
    {
        var next=new Dictionary<string,Account>(rows,rows.Comparer){[a.Name]=a};
        var temp=file+"."+Guid.NewGuid().ToString("N");
        try
        {
            using(var output=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
            {
                JsonSerializer.Serialize(output,next.Values);
                output.Flush(true);
            }
            File.Move(temp,file,true);
            rows=next;
        }
        finally { File.Delete(temp); }
    }

    internal async Task<(string Status,string? Ticket)> Login(string name,string owner,string? password,bool join,CancellationToken ct)
    {
        if(!Wire.Name(name)||name is "主机角色" or "小队" || !Wire.Hex(owner) ||
           password is not {Length:>=8 and <=64} || password.Any(char.IsControl)) return ("password",null);
        Account? before;
        lock(gate)
        {
            rows.TryGetValue(name,out before);
            if(before!=null && before.Owner!=owner) return ("password",null);
            if(before?.Banned==true) return ("banned",null);
        }
        if(!await workers.WaitAsync(TimeSpan.FromSeconds(5),ct)) return ("busy",null);
        try
        {
            var salt=before?.Salt??RandomNumberGenerator.GetBytes(16);
            var verifier=await Task.Run(()=>Rfc2898DeriveBytes.Pbkdf2(password,salt,600000,HashAlgorithmName.SHA256,32),ct);
            ct.ThrowIfCancellationRequested();
            lock(gate)
            {
                if(before==null)
                {
                    if(rows.ContainsKey(name)||rows.Values.Any(a=>a.Owner==owner)) return ("password",null);
                    if(rows.Count>=PlayerStore.MaxPlayers) return ("full",null);
                    Commit(new(name,owner,salt,verifier));
                }
                else
                {
                    if(rows[name].Banned) return ("banned",null);
                    if(!CryptographicOperations.FixedTimeEquals(before.Verifier,verifier)) return ("password",null);
                }
                string? ticket=null;
                if(join)
                {
                    ticket=Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
                    grants[name]=(Hash(ticket),Environment.TickCount64+300000);
                }
                return (before==null?"registered":"ok",ticket);
            }
        }
        finally { workers.Release(); }
    }
    private static string Hash(string ticket)=>Convert.ToHexString(SHA256.HashData(Encoding.ASCII.GetBytes(ticket)));
    internal bool Redeem(string name,string? ticket)
    {
        lock(gate)
        {
            if(!Wire.Hex(ticket)||!grants.TryGetValue(name,out var grant)||grant.Until<Environment.TickCount64||
               rows[name].Banned||grant.Hash!=Hash(ticket!)) return false;
            return grants.Remove(name);
        }
    }
    internal bool Permitted(string name,bool admin=false)
    {
        lock(gate) return rows.TryGetValue(name,out var a)&&!a.Banned&&(!admin||a.Admin);
    }
    internal bool Command(string command)
    {
        var parts=command.Split(' ',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries);
        if(parts.Length==0 || !Wire.Name(parts[^1])) return false;
        lock(gate)
        {
            if(!rows.TryGetValue(parts[^1],out var a)) return false;
            Account? change=parts switch {
                ["admin","add",_]=>a with{Admin=true},
                ["admin","remove",_]=>a with{Admin=false},
                ["ban",_]=>a with{Banned=true,Admin=false},
                ["unban",_]=>a with{Banned=false},
                _=>null
            };
            if(change==null) return false;
            Commit(change);
            if(change.Banned) grants.Remove(a.Name);
            Log.Info($"Account <{a.Name}> admin={change.Admin} banned={change.Banned}");
            return true;
        }
    }
}
