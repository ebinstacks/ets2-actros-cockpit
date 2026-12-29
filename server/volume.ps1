param(
    [string]$Action = 'get',
    [int]$Level = -1
)
$ErrorActionPreference = 'Stop'

$code = @'
using System;
using System.Runtime.InteropServices;

public static class WinAudio {
    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice {
        int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }
    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator {
        int NotImpl1();
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppDevice);
    }
    [Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioEndpointVolume {
        int RegisterControlChangeNotify(IntPtr pNotify);
        int UnregisterControlChangeNotify(IntPtr pNotify);
        int GetChannelCount(out int pnChannelCount);
        int SetMasterVolumeLevel(float fLevelDB, ref Guid pguidEventContext);
        int SetMasterVolumeLevelScalar(float fLevel, ref Guid pguidEventContext);
        int GetMasterVolumeLevel(out float pfLevelDB);
        int GetMasterVolumeLevelScalar(out float pfLevel);
        int SetChannelVolumeLevel(uint nChannel, float fLevelDB, ref Guid pguidEventContext);
        int SetChannelVolumeLevelScalar(uint nChannel, float fLevel, ref Guid pguidEventContext);
        int GetChannelVolumeLevel(uint nChannel, out float pfLevelDB);
        int GetChannelVolumeLevelScalar(uint nChannel, out float pfLevel);
        int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, ref Guid pguidEventContext);
        int GetMute(out bool pbMute);
    }
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumeratorComObject {}

    private static IAudioEndpointVolume GetVol() {
        var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
        IMMDevice dev;
        Marshal.ThrowExceptionForHR(enumerator.GetDefaultAudioEndpoint(0, 1, out dev));
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object epv;
        Marshal.ThrowExceptionForHR(dev.Activate(ref iid, 23, IntPtr.Zero, out epv));
        return (IAudioEndpointVolume)epv;
    }

    public static int GetLevel() {
        float v;
        Marshal.ThrowExceptionForHR(GetVol().GetMasterVolumeLevelScalar(out v));
        return (int)Math.Round(v * 100.0f);
    }

    public static bool GetMute() {
        bool m;
        Marshal.ThrowExceptionForHR(GetVol().GetMute(out m));
        return m;
    }

    public static void SetLevel(int pct) {
        float v = Math.Max(0.0f, Math.Min(1.0f, pct / 100.0f));
        Guid g = Guid.Empty;
        Marshal.ThrowExceptionForHR(GetVol().SetMasterVolumeLevelScalar(v, ref g));
    }

    public static void ToggleMute() {
        var vol = GetVol();
        bool m;
        Marshal.ThrowExceptionForHR(vol.GetMute(out m));
        Guid g = Guid.Empty;
        Marshal.ThrowExceptionForHR(vol.SetMute(!m, ref g));
    }
}
'@

try {
    Add-Type -TypeDefinition $code -Language CSharp
    if ($Action -eq 'set' -and $Level -ge 0 -and $Level -le 100) {
        [WinAudio]::SetLevel($Level)
    } elseif ($Action -eq 'mute') {
        [WinAudio]::ToggleMute()
    }
    $lvl = [WinAudio]::GetLevel()
    $mut = [WinAudio]::GetMute()
    Write-Output ('{"ok":true,"volume":' + $lvl + ',"muted":' + ($mut.ToString().ToLower()) + '}')
} catch {
    Write-Output ('{"ok":false,"err":' + ($_.Exception.Message | ConvertTo-Json) + '}')
}
