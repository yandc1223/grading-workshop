using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;

internal static class ScoreButtons
{
    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr context);

    [DllImport("shcore.dll")]
    private static extern int SetProcessDpiAwareness(int awareness);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hwnd);

    [DllImport("user32.dll")]
    private static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);

    private static int Main(string[] args)
    {
        try
        {
            EnablePhysicalPixels();
            if (args.Length == 4 && args[0] == "capture-window")
                return CaptureWindow(new IntPtr(long.Parse(args[1])), int.Parse(args[2]), int.Parse(args[3]));
            var hwnd = new IntPtr(long.Parse(args[0]));
            var root = AutomationElement.FromHandle(hwnd);
            var area = new Rect(int.Parse(args[1]), int.Parse(args[2]), int.Parse(args[3]), int.Parse(args[4]));
            if (args.Length == 6 && args[5] == "locate-total")
                return LocateTotal(root, area, WindowScale(hwnd));
            bool layout = args.Length == 6 && args[5] == "locate-buttons";
            return ReadButtons(root, area, layout);
        }
        catch (Exception) { return 1; }
    }

    private const string SubmitLabel = @"^(提交(?:分数|评分|得分|评阅)?|确认提交|保存并(?:换卷|下一份)|Submit(?: score| grade)?)$";

    private static int ReadButtons(AutomationElement root, Rect area, bool layout)
    {
        if (layout)
        {
            root = root.FindFirst(TreeScope.Descendants,
                new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document));
            if (root == null || root.Current.IsOffscreen) return 0;
        }
        var condition = new OrCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.RadioButton),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Hyperlink));
        var seen = new HashSet<string>();
        foreach (AutomationElement button in root.FindAll(TreeScope.Descendants, condition))
        {
            var info = button.Current;
            Rect bounds = info.BoundingRectangle;
            if (bounds.IsEmpty || bounds.Width < 2 || bounds.Height < 2 || !info.IsEnabled || info.IsOffscreen)
                continue;
            var center = new Point((int)(bounds.Left + bounds.Width / 2), (int)(bounds.Top + bounds.Height / 2));
            if (!area.Contains(center)) continue;
            string label = (info.Name ?? "").Normalize(NormalizationForm.FormKC).Trim();
            var number = Regex.Match(label, @"^(?:得分\s*[:：]?\s*)?([0-9]{1,4}(?:\.[0-9]{1,4})?)\s*分?$");
            bool submit = layout && info.ControlType != ControlType.RadioButton &&
                Regex.IsMatch(label, SubmitLabel, RegexOptions.IgnoreCase);
            if (!number.Success && !submit) continue;
            if (layout)
            {
                // An overlapping operator can cover the browser during capture. Writing still hit-tests.
                if (!area.Contains(bounds)) continue;
                string row = string.Format(CultureInfo.InvariantCulture, "{0}\t{1}\t{2}\t{3}\t{4}",
                    submit ? "submit" : number.Groups[1].Value, (int)Math.Floor(bounds.Left), (int)Math.Floor(bounds.Top),
                    (int)Math.Ceiling(bounds.Right), (int)Math.Ceiling(bounds.Bottom));
                if (seen.Add(row)) Console.WriteLine(row);
                continue;
            }
            var hit = AutomationElement.FromPoint(center);
            while (hit != null && !Automation.Compare(hit, button) && !Automation.Compare(hit, root))
                hit = TreeWalker.RawViewWalker.GetParent(hit);
            if (hit != null && Automation.Compare(hit, button))
                Console.WriteLine("{0}\t{1}\t{2}", number.Groups[1].Value, (int)center.X, (int)center.Y);
        }
        return 0;
    }

    private static void EnablePhysicalPixels()
    {
        try
        {
            if (SetProcessDpiAwarenessContext(new IntPtr(-4)) ||
                SetProcessDpiAwarenessContext(new IntPtr(-3))) return;
        }
        catch (EntryPointNotFoundException) { }
        try { SetProcessDpiAwareness(2); }
        catch (EntryPointNotFoundException) { SetProcessDPIAware(); }
        catch (DllNotFoundException) { SetProcessDPIAware(); }
    }

    private static double WindowScale(IntPtr hwnd)
    {
        try { return Math.Max(96u, GetDpiForWindow(hwnd)) / 96.0; }
        catch (EntryPointNotFoundException) { return 1.0; }
    }

    private static int CaptureWindow(IntPtr hwnd, int width, int height)
    {
        const uint RenderFullContent = 2;
        if (width <= 0 || height <= 0 || (long)width * height > 60000000)
            return 1;
        using (var image = new System.Drawing.Bitmap(width, height, System.Drawing.Imaging.PixelFormat.Format32bppRgb))
        {
            using (var graphics = System.Drawing.Graphics.FromImage(image))
            {
                var hdc = graphics.GetHdc();
                try
                {
                    if (!PrintWindow(hwnd, hdc, RenderFullContent)) return 1;
                }
                finally { graphics.ReleaseHdc(hdc); }
            }
            using (var data = new MemoryStream())
            {
                image.Save(data, System.Drawing.Imaging.ImageFormat.Png);
                data.Position = 0;
                data.CopyTo(Console.OpenStandardOutput());
            }
        }
        return 0;
    }

    private static int LocateTotal(AutomationElement root, Rect area, double scale)
    {
        var document = root.FindFirst(TreeScope.Descendants,
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Document));
        if (document == null || document.Current.IsOffscreen) return 0;

        var candidates = document.FindAll(TreeScope.Descendants, new OrCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Edit),
            new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Spinner)));
        var submits = new HashSet<Rect>();
        var fields = new Dictionary<Rect, bool>();
        foreach (AutomationElement candidate in candidates)
        {
            var info = candidate.Current;
            Rect bounds = info.BoundingRectangle;
            if (info.IsOffscreen || bounds.IsEmpty || bounds.Width < 10 * scale || bounds.Height < 8 * scale ||
                !area.Contains(bounds)) continue;
            string name = (info.Name ?? "").Normalize(NormalizationForm.FormKC).Trim();
            if (info.ControlType == ControlType.Button)
            {
                if (Regex.IsMatch(name, SubmitLabel, RegexOptions.IgnoreCase))
                    submits.Add(bounds);
                continue;
            }
            if (!info.IsEnabled || bounds.Height > 72 * scale || bounds.Width > 8 * bounds.Height) continue;
            bool scoreName = Regex.IsMatch(name, @"^(分数|得分|评分|总分|填分|Score|Total score)[:：]?$",
                RegexOptions.IgnoreCase);
            if (name.Length > 0 && !scoreName) continue;
            object pattern;
            if (candidate.TryGetCurrentPattern(ValuePattern.Pattern, out pattern))
            {
                var value = ((ValuePattern)pattern).Current;
                if (value.IsReadOnly || !Regex.IsMatch((value.Value ?? "").Trim(), @"^(?:[0-9]+(?:\.[0-9]+)?)?$"))
                    continue;
            }
            else if (!candidate.TryGetCurrentPattern(RangeValuePattern.Pattern, out pattern) ||
                     ((RangeValuePattern)pattern).Current.IsReadOnly)
                continue;
            fields[bounds] = scoreName;
        }
        if (submits.Count != 1) return 0;
        Rect submit = default(Rect);
        foreach (Rect bound in submits) submit = bound;
        var matching = new List<Rect>();
        foreach (var entry in fields)
        {
            Rect field = entry.Key;
            double center = field.Left + field.Width / 2;
            if (field.Bottom <= submit.Top + submit.Height * .25 &&
                submit.Top - field.Bottom <= submit.Height * 6 &&
                center >= submit.Left && center <= submit.Right &&
                (entry.Value || field.Width <= submit.Width * 1.25))
                matching.Add(field);
        }
        if (matching.Count == 1)
        {
            WriteBounds(matching[0]);
            WriteBounds(submit);
        }
        return 0;
    }

    private static void WriteBounds(Rect bounds)
    {
        Console.WriteLine("{0}\t{1}\t{2}\t{3}", (int)Math.Floor(bounds.Left), (int)Math.Floor(bounds.Top),
            (int)Math.Ceiling(bounds.Right), (int)Math.Ceiling(bounds.Bottom));
    }
}
