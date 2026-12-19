// SteamCMD on Windows uses console reads for the hidden password prompt.
// Use a private Windows pseudoconsole so a server with redirected stdio still
// has an isolated input path. Only the verified child is connected to it.
using System;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using System.ComponentModel;
using System.Security;
using System.Collections.Concurrent;

public sealed class SteamConsole : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    struct Startup {
        public int cb;
        public IntPtr reserved,desktop,title;
        public int x,y,w,h,cols,rows,attr,flags;
        public short show,bytes;
        public IntPtr buffer,input,output,error,attributes;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInfo { public IntPtr process,thread; public int pid,tid; }
    const string kernel="kernel32.dll";
    [DllImport(kernel, SetLastError=true)] static extern bool CreatePipe(out SafeFileHandle read, out SafeFileHandle write, IntPtr a,int size);
    [DllImport(kernel)] static extern int CreatePseudoConsole(int size,SafeFileHandle input,SafeFileHandle output,int flags,out IntPtr pc);
    [DllImport(kernel)] static extern void ClosePseudoConsole(IntPtr pc);
    [DllImport(kernel, SetLastError=true)] static extern bool InitializeProcThreadAttributeList(IntPtr ptr,int n,int flags,ref IntPtr bytes);
    [DllImport(kernel, SetLastError=true)] static extern bool UpdateProcThreadAttribute(IntPtr ptr,int flags,IntPtr key,IntPtr value,IntPtr size,IntPtr prev,IntPtr ret);
    [DllImport(kernel)] static extern void DeleteProcThreadAttributeList(IntPtr ptr);
    [DllImport(kernel, SetLastError=true,CharSet=CharSet.Unicode)] static extern bool CreateProcessW(string exe,StringBuilder command,IntPtr ps,IntPtr ts,bool inherit,int flags,IntPtr env,string cwd,ref Startup startup,out ProcessInfo pi);
    [DllImport(kernel)] static extern bool CloseHandle(IntPtr h);
    [DllImport(kernel)] static extern bool GetExitCodeProcess(IntPtr proc, out int status);
    [DllImport(kernel)] static extern int WaitForSingleObject(IntPtr proc,int timeout);
    [DllImport(kernel)] static extern IntPtr GetStdHandle(int which);
    [DllImport(kernel)] static extern bool SetStdHandle(int which,IntPtr value);

    IntPtr pc,process;
    FileStream input,output;
    Task pump;
    readonly BlockingCollection<string> events = new BlockingCollection<string>();
    static void Require(bool ok) { if(!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }

    public SteamConsole(string executable,string[] options)
    {
        if (!Path.GetFileName(executable).Equals("steamcmd.exe",StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException();
        var command=new StringBuilder("\""+executable+"\"");
        foreach(var option in options) {
            if (option.IndexOfAny(new[]{'"','\r','\n'})>=0) throw new ArgumentException();
            command.Append(" \"").Append(option).Append("\"");
        }
        Require(CreatePipe(out var appIn,out var toApp,IntPtr.Zero,0));
        using(appIn) using(var fromAppInit = new HandleGuard(toApp)) {
            Require(CreatePipe(out var fromApp,out var appOut,IntPtr.Zero,0));
            using(appOut) using(var toAppInit = new HandleGuard(fromApp)) {
                Marshal.ThrowExceptionForHR(CreatePseudoConsole((100<<16)|220,appIn,appOut,0,out pc));
                try {
                    IntPtr bytes=IntPtr.Zero;
                    InitializeProcThreadAttributeList(IntPtr.Zero,1,0,ref bytes);
                    var start=new Startup { cb=Marshal.SizeOf<Startup>(),attributes=Marshal.AllocHGlobal(bytes) };
                    bool initialized=false;
                    try {
                        Require(initialized=InitializeProcThreadAttributeList(start.attributes,1,0,ref bytes));
                        Require(UpdateProcThreadAttribute(start.attributes,0,(IntPtr)0x20016,pc,(IntPtr)IntPtr.Size,IntPtr.Zero,IntPtr.Zero));
                        // A redirected parent std handle can take precedence over
                        // the new console on Windows. Keep the child isolated.
                        ProcessInfo pi;
                        var old=new[]{GetStdHandle(-10),GetStdHandle(-11),GetStdHandle(-12)};
                        try {
                            for(int i=0;i<3;i++) Require(SetStdHandle(-10-i,IntPtr.Zero));
                            Require(CreateProcessW(executable,command,IntPtr.Zero,IntPtr.Zero,false,0x80000,IntPtr.Zero,
                                Path.GetDirectoryName(executable),ref start,out pi));
                        } finally {for(int i=0;i<3;i++) SetStdHandle(-10-i,old[i]);}
                        process=pi.process; CloseHandle(pi.thread);
                    } finally {
                        if(initialized) DeleteProcThreadAttributeList(start.attributes);
                        Marshal.FreeHGlobal(start.attributes);
                    }
                    input=new FileStream(fromAppInit.Take(),FileAccess.Write);
                    output=new FileStream(toAppInit.Take(),FileAccess.Read);
                    pump=Task.Run(Drain);
                } catch { Dispose(); throw; }
            }
        }
    }

    sealed class HandleGuard : IDisposable {
        SafeFileHandle h;
        public HandleGuard(SafeFileHandle file) {h=file;}
        public SafeFileHandle Take() {var result=h;h=null;return result;}
        public void Dispose() {if(h!=null)h.Dispose();}
    }
    void Drain() {
        using(var text = new StreamReader(output,new UTF8Encoding(false))) {
            var chars=new char[2048];
            int n;
            try { while((n=text.Read(chars,0,chars.Length))!=0) events.Add(new string(chars,0,n)); }
            catch(IOException) {}
            finally { events.CompleteAdding(); }
        }
    }
    public bool Exited {get {return WaitForSingleObject(process,0)==0;}}
    public int ExitCode {get {Require(GetExitCodeProcess(process,out var code));return code;}}
    public string Next() {return events.TryTake(out var value,200) ? value : null;}
    public void Quit() {
        if(Exited) return;
        var data = Encoding.ASCII.GetBytes("quit\r");
        input.Write(data,0,data.Length);
        input.Flush();
    }
    public void Respond(SecureString secret) {
        if (Exited) throw new IOException();
        IntPtr ptr=Marshal.SecureStringToGlobalAllocUnicode(secret);
        char[] chars=new char[secret.Length+1];
        try {
            Marshal.Copy(ptr,chars,0,secret.Length);
            chars[secret.Length]='\r';
            var data=Encoding.UTF8.GetBytes(chars);
            try {input.Write(data,0,data.Length);input.Flush();}
            finally {Array.Clear(data,0,data.Length);}
        } finally {Array.Clear(chars,0,chars.Length);Marshal.ZeroFreeGlobalAllocUnicode(ptr);}
    }
    public void Dispose() {
        if(input!=null) input.Dispose();
        if(pc!=IntPtr.Zero) {ClosePseudoConsole(pc);pc=IntPtr.Zero;}
        if(pump!=null) pump.Wait(3000);
        if(output!=null) output.Dispose();
        if(process!=IntPtr.Zero) {CloseHandle(process);process=IntPtr.Zero;}
    }
}
