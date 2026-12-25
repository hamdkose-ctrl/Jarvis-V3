using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class PdfWebViewHost
{
    private const string Ui = "https://jarvis-ui.invalid";
    private const string Pdf = "https://jarvis-pdf.invalid";
    private const string Base = "default-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; ";
    private const string Html = "text/html; charset=utf-8";
    private const string Js = "text/javascript; charset=utf-8";
    private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);

    private sealed class Resource
    {
        internal readonly byte[] Data;
        internal readonly string Type, Policy;
        internal Resource(byte[] data, string type, string policy)
        { Data = data; Type = type; Policy = policy; }
    }

    private readonly Dictionary<string, Resource> resources = new Dictionary<string, Resource>();
    private readonly string profile;
    private readonly int maxResult, deadline;
    private int status = 1;

    private PdfWebViewHost(string[] args, BinaryReader input)
    {
        if (args.Length != 5 || !Path.IsPathRooted(args[0])) throw new InvalidDataException();
        profile = args[0];
        int maxInput = Positive(args[1]);
        maxResult = Positive(args[2]);
        int maxPixels = int.Parse(args[3]);
        if (maxPixels < 0) throw new InvalidDataException();
        deadline = Positive(args[4]);

        int headerSize = input.ReadInt32();
        if (headerSize < 1 || headerSize > 16384) throw new InvalidDataException();
        var serializer = new JavaScriptSerializer { MaxJsonLength = 16384 };
        var header = serializer.Deserialize<Dictionary<string, object>>(Utf8.GetString(Exactly(input, headerSize)));
        object rawSize;
        if (header == null || !header.TryGetValue("sourceBytes", out rawSize) || !(rawSize is int))
            throw new InvalidDataException();
        int sourceSize = (int)rawSize;
        if (sourceSize < 5 || sourceSize > maxInput) throw new InvalidDataException();
        byte[] bytes = Exactly(input, sourceSize);
        if (Utf8.GetString(bytes, 0, 5) != "%PDF-") throw new InvalidDataException();

        byte[] bridge = Embedded("jarvis.pdf.bridge");
        byte[] worker = Embedded("jarvis.pdf.worker");
        byte[] glue = Asset("index.browser.js", "2B8B6DB33451F2599385697FE5BF634ABDFBB093FEC497FEBD7FB60B5AEEA8CA", 293211);
        byte[] wasm = Asset("pdfium.wasm", "5E4CD023C3DAD4A895B3571CA573D3FC51BAC6DE48360D95283134385B954EAA", 4646932);
        Put(Ui + "/", Utf8.GetBytes("<!doctype html><iframe id=pdf src=\"" + Pdf
            + "/frame\" sandbox=\"allow-scripts allow-same-origin\"></iframe><script defer src=/bridge.js></script>"),
            Html, "script-src 'self'; connect-src 'self'; frame-src " + Pdf);
        Put(Ui + "/bridge.js", bridge, Js, "");
        Put(Ui + "/input", bytes, "application/octet-stream", "");
        Put(Ui + "/glue", glue, "application/octet-stream", "");
        Put(Ui + "/wasm", wasm, "application/octet-stream", "");
        byte[] control = Utf8.GetBytes(serializer.Serialize(new {
            command = header, budget = new {maxResultBytes = maxResult, maxPixels = maxPixels}
        }));
        Put(Ui + "/command", control, "application/json; charset=utf-8", "");
        Put(Pdf + "/frame", Utf8.GetBytes("<!doctype html><script defer src=/bridge.js></script>"),
            Html, "script-src 'self'; connect-src 'none'; worker-src 'self'");
        Put(Pdf + "/bridge.js", bridge, Js, "");
        Put(Pdf + "/worker.mjs", worker, Js, "script-src blob: 'wasm-unsafe-eval'; connect-src 'none'");
    }

    private void Put(string url, byte[] bytes, string type, string policy)
    { resources.Add(url, new Resource(bytes, type, Base + policy)); }

    private static int Positive(string value)
    {
        int parsed;
        if (!int.TryParse(value, out parsed) || parsed < 1) throw new InvalidDataException();
        return parsed;
    }

    private static byte[] Exactly(BinaryReader input, int length)
    {
        byte[] bytes = input.ReadBytes(length);
        if (bytes.Length != length) throw new EndOfStreamException();
        return bytes;
    }

    private static byte[] Asset(string name, string hash, int size)
    {
        string folder = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        using (var input = new BinaryReader(File.OpenRead(Path.Combine(folder, name))))
        using (var digest = SHA256.Create()) {
            if (input.BaseStream.Length != size) throw new InvalidDataException();
            byte[] bytes = Exactly(input, size);
            string measured = BitConverter.ToString(digest.ComputeHash(bytes)).Replace("-", "");
            if (!String.Equals(measured, hash, StringComparison.Ordinal)) throw new InvalidDataException();
            return bytes;
        }
    }

    private static byte[] Embedded(string name)
    {
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        using (var buffer = new MemoryStream()) {
            if (stream == null) throw new InvalidDataException();
            stream.CopyTo(buffer);
            return buffer.ToArray();
        }
    }

    private void Configure(CoreWebView2Environment env, CoreWebView2 web, TaskCompletionSource<string> result)
    {
        web.Settings.AreHostObjectsAllowed = false;
        web.Settings.IsWebMessageEnabled = true;
        web.Settings.AreDevToolsEnabled = false;
        web.Settings.AreDefaultContextMenusEnabled = false;
        web.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
        web.NewWindowRequested += (s, e) => e.Handled = true;
        web.DownloadStarting += (s, e) => e.Cancel = true;
        web.NavigationStarting += (s, e) => e.Cancel = e.Uri != Ui + "/";
        web.FrameNavigationStarting += (s, e) => e.Cancel = e.Uri != Pdf + "/frame";
        web.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
            CoreWebView2WebResourceRequestSourceKinds.All);
        web.WebResourceRequested += (s, e) => {
            string url = e.Request.Uri;
            if (url.StartsWith("blob:" + Pdf + "/", StringComparison.Ordinal)) return;
            Resource asset;
            if (e.Request.Method != "GET" || !resources.TryGetValue(url, out asset)) {
                e.Response = env.CreateWebResourceResponse(null, 403, "Forbidden", "");
                return;
            }
            e.Response = env.CreateWebResourceResponse(new MemoryStream(asset.Data, false), 200, "OK",
                "Content-Type: " + asset.Type + "\r\nContent-Security-Policy: " + asset.Policy
                + "\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff");
        };
        web.WebMessageReceived += (s, e) => {
            if (e.Source != Ui + "/" || result.Task.IsCompleted) return;
            try {
                string data = e.TryGetWebMessageAsString();
                if (data != null && data.Length <= maxResult && Utf8.GetByteCount(data) <= maxResult)
                    result.TrySetResult(data);
            } catch (ArgumentException) { }
        };
        web.ProcessFailed += (s, e) => result.TrySetResult(null);
    }

    private async Task Render(Form form, WebView2 view, Task cancel, BinaryWriter output)
    {
        var browserExited = new TaskCompletionSource<bool>();
        var result = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        Task timeout = Task.Delay(deadline);
        bool started = false;
        string payload = null;
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, profile,
                new CoreWebView2EnvironmentOptions("--disable-background-networking --disable-extensions --disable-sync"));
            if (cancel.IsCompleted || timeout.IsCompleted) throw new OperationCanceledException();
            env.BrowserProcessExited += (s, e) => browserExited.TrySetResult(true);
            started = true;
            Task initialize = view.EnsureCoreWebView2Async(env);
            if (await Task.WhenAny(initialize, cancel, timeout) != initialize) throw new OperationCanceledException();
            await initialize;
            Configure(env, view.CoreWebView2, result);
            view.CoreWebView2.Navigate(Ui + "/");
            if (await Task.WhenAny(result.Task, cancel, timeout) == result.Task && !cancel.IsCompleted)
                payload = await result.Task;
        } catch (Exception) { payload = null; }
        view.Dispose();  // Outside the WebMessageReceived callback.
        bool drained = !started || await Task.WhenAny(browserExited.Task, Task.Delay(12000)) == browserExited.Task;
        if (drained && payload != null && !cancel.IsCompleted) {
            byte[] bytes = Utf8.GetBytes(payload);
            output.Write(bytes.Length);
            output.Write(bytes);
            output.Flush();
            status = 0;
        } else {
            status = drained ? 2 : 3;
        }
        form.Close();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try {
            var stdout = new BinaryWriter(Console.OpenStandardOutput());
            var stdin = new BinaryReader(Console.OpenStandardInput());
            var host = new PdfWebViewHost(args, stdin);
            // The parent keeps this pipe open during the job. A byte or EOF cancels.
            Task cancel = Task.Run(() => stdin.BaseStream.ReadByte());
            using (var form = new Form())
            using (var view = new WebView2()) {
                form.Opacity = 0;
                form.ShowInTaskbar = false;
                view.Dock = DockStyle.Fill;
                form.Controls.Add(view);
                form.Shown += async (s, e) => {
                    try { await host.Render(form, view, cancel, stdout); }
                    catch (Exception) { host.status = 4; form.Close(); }
                };
                Application.Run(form);
                return host.status;
            }
        } catch (Exception) { return 4; }
    }
}
