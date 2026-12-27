// StrafeTelemetry —— CS2 本地创意工坊 (-insecure) 实时运动遥测插件 (CounterStrikeSharp)
// 每个服务器 tick 通过本地 UDP 推送: AbsVelocity.Length2D()、vx/vy/vz、on_ground、视角 yaw、按键位
// EventWeaponFire 触发时推送开枪事件（含开枪瞬间速度）。
// 时间戳 q = Stopwatch.GetTimestamp()：Windows 上即 QueryPerformanceCounter，
// 与 Python 采集端的 QPC 是同一个单调时钟。
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Text;
using CounterStrikeSharp.API;
using CounterStrikeSharp.API.Core;
using CounterStrikeSharp.API.Core.Attributes.Registration;
using CounterStrikeSharp.API.Modules.Cvars;

namespace StrafeTelemetry;

public sealed class StrafeTelemetryPlugin : BasePlugin
{
    public override string ModuleName => "StrafeTelemetry";
    public override string ModuleVersion => "1.0.0";
    public override string ModuleAuthor => "cs2-rt-tool";
    public override string ModuleDescription => "Per-tick horizontal velocity + weapon_fire over local UDP";

    private UdpClient? _udp;
    private long _lastMeta;
    private int _port = 27999;

    public override void Load(bool hotReload)
    {
        var env = Environment.GetEnvironmentVariable("STRAFE_UDP_PORT");
        if (int.TryParse(env, out var p) && p > 0 && p < 65536) _port = p;
        _udp = new UdpClient();
        _udp.Connect(new IPEndPoint(IPAddress.Loopback, _port));
        RegisterListener<Listeners.OnTick>(OnTick);
        Console.WriteLine($"[StrafeTelemetry] loaded, UDP -> 127.0.0.1:{_port}, QPC freq {Stopwatch.Frequency}");
    }

    public override void Unload(bool hotReload)
    {
        _udp?.Dispose();
        _udp = null;
    }

    private static CCSPlayerController? Target()
    {
        foreach (var pl in Utilities.GetPlayers())
        {
            if (pl is { IsValid: true, IsBot: false, IsHLTV: false } && pl.PawnIsAlive)
                return pl;
        }
        return null;
    }

    private void OnTick()
    {
        var now = Stopwatch.GetTimestamp();
        if (now - _lastMeta >= Stopwatch.Frequency)
        {
            _lastMeta = now;
            SendMeta(now);
        }
        var pl = Target();
        if (pl == null) return;
        var pawn = pl.PlayerPawn.Value;
        if (pawn == null || !pawn.IsValid) return;
        Send(Line("tick", now, pl, pawn, null));
    }

    [GameEventHandler]
    public HookResult OnWeaponFire(EventWeaponFire ev, GameEventInfo info)
    {
        var now = Stopwatch.GetTimestamp();
        var pl = ev.Userid;
        if (pl == null || !pl.IsValid || pl.IsBot) return HookResult.Continue;
        var pawn = pl.PlayerPawn.Value;
        if (pawn == null || !pawn.IsValid) return HookResult.Continue;
        Send(Line("fire", now, pl, pawn, ev.Weapon));
        return HookResult.Continue;
    }

    private static string Line(string type, long q, CCSPlayerController pl, CCSPlayerPawn pawn, string? weapon)
    {
        var v = pawn.AbsVelocity;
        var yaw = pawn.EyeAngles.Y;
        var onGround = (pawn.Flags & 1u) != 0 ? 1 : 0; // FL_ONGROUND
        var buttons = (ulong)pl.Buttons;
        var w = weapon == null ? "" : FormattableString.Invariant($",\"w\":\"{Escape(weapon)}\"");
        return FormattableString.Invariant(
            $"{{\"t\":\"{type}\",\"q\":{q},\"tk\":{Server.TickCount},\"ct\":{Server.CurrentTime:R},\"sl\":{pl.Slot},\"vx\":{v.X:R},\"vy\":{v.Y:R},\"vz\":{v.Z:R},\"sp\":{v.Length2D():R},\"og\":{onGround},\"yaw\":{yaw:R},\"b\":{buttons}{w}}}");
    }

#pragma warning disable CS0618 // ConVar.Find 仍可用；ConVar<T> 需要已知类型的强类型声明
    private void SendMeta(long q)
    {
        static float F(string name)
        {
            var cv = ConVar.Find(name);
            return cv == null ? -1f : cv.GetPrimitiveValue<float>();
        }
        var auws = ConVar.Find("sv_accelerate_use_weapon_speed");
        var auwsVal = auws == null ? -1 : (auws.GetPrimitiveValue<bool>() ? 1 : 0);
        Send(FormattableString.Invariant(
            $"{{\"t\":\"meta\",\"q\":{q},\"f\":{Stopwatch.Frequency},\"hr\":{(Stopwatch.IsHighResolution ? 1 : 0)},\"tk\":{Server.TickCount},\"acc\":{F("sv_accelerate"):R},\"fr\":{F("sv_friction"):R},\"ss\":{F("sv_stopspeed"):R},\"ms\":{F("sv_maxspeed"):R},\"auws\":{auwsVal},\"map\":\"{Escape(Server.MapName)}\"}}"));
    }

#pragma warning restore CS0618

    private static string Escape(string s) => s.Replace("\\", "\\\\").Replace("\"", "\\\"");

    private void Send(string line)
    {
        if (_udp == null) return;
        try
        {
            var bytes = Encoding.UTF8.GetBytes(line);
            _udp.Send(bytes, bytes.Length);
        }
        catch (SocketException)
        {
            // 采集端未启动时 ICMP 端口不可达会反馈为 SocketException，忽略即可
        }
    }
}
