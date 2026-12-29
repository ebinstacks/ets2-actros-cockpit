$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Write-EmptyMedia([string]$err = '') {
    $obj = [ordered]@{
        ok        = $true
        active    = $false
        app       = ''
        title     = ''
        artist    = ''
        album     = ''
        status    = 'Closed'
        pos       = 0
        dur       = 0
        canPause  = $false
        canPlay   = $false
        canNext   = $false
        canPrev   = $false
        canStop   = $false
        thumb     = ''
    }
    if ($err) { $obj['err'] = $err }
    Write-Output ($obj | ConvertTo-Json -Compress)
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
    $null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType=WindowsRuntime]

    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]

    function Await-Op($op, [Type]$resultType) {
        $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
        $task.Wait(3000) | Out-Null
        if (-not $task.IsCompleted) { throw 'WinRT timeout' }
        return $task.Result
    }

    $mgr = Await-Op ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    $session = $mgr.GetCurrentSession()
    if (-not $session) {
        $sessions = $mgr.GetSessions()
        if ($sessions -and $sessions.Count -gt 0) {
            foreach ($s in $sessions) {
                $pb = $s.GetPlaybackInfo()
                if ($pb -and $pb.PlaybackStatus.ToString() -eq 'Playing') {
                    $session = $s
                    break
                }
            }
            if (-not $session) { $session = $sessions[0] }
        }
    }

    if (-not $session) {
        Write-EmptyMedia
        exit 0
    }

    $appId = ''
    try { $appId = [string]$session.SourceAppUserModelId } catch {}

    $pbInfo = $session.GetPlaybackInfo()
    $status = 'Unknown'
    $canPause = $false; $canPlay = $false; $canNext = $false; $canPrev = $false; $canStop = $false
    if ($pbInfo) {
        $status = [string]$pbInfo.PlaybackStatus
        $ctrls = $pbInfo.Controls
        if ($ctrls) {
            $canPause = [bool]$ctrls.IsPauseEnabled
            $canPlay  = [bool]$ctrls.IsPlayEnabled
            $canNext  = [bool]$ctrls.IsNextEnabled
            $canPrev  = [bool]$ctrls.IsPreviousEnabled
            $canStop  = [bool]$ctrls.IsStopEnabled
        }
    }

    $title = ''; $artist = ''; $album = ''; $thumb = ''
    $props = $null
    try {
        $props = Await-Op ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    } catch {}

    if ($props) {
        $title  = [string]$props.Title
        $artist = [string]$props.Artist
        $album  = [string]$props.AlbumTitle
        try {
            if ($props.Thumbnail) {
                $stream = Await-Op ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
                if ($stream -and $stream.Size -gt 0 -and $stream.Size -le 1500000) {
                    $netStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
                    $ms = New-Object System.IO.MemoryStream
                    $netStream.CopyTo($ms)
                    $bytes = $ms.ToArray()
                    $ct = 'image/jpeg'
                    if ($stream.ContentType) { $ct = [string]$stream.ContentType }
                    if ($bytes.Length -gt 100) {
                        $thumb = 'data:' + $ct + ';base64,' + [Convert]::ToBase64String($bytes)
                    }
                    $ms.Dispose()
                    $netStream.Dispose()
                }
                if ($stream) { $stream.Dispose() }
            }
        } catch {}
    }

    $pos = 0.0; $dur = 0.0
    try {
        $tl = $session.GetTimelineProperties()
        if ($tl) {
            $pos = [Math]::Max(0.0, $tl.Position.TotalSeconds)
            $dur = [Math]::Max(0.0, ($tl.EndTime - $tl.StartTime).TotalSeconds)
            if ($status -eq 'Playing' -and $tl.LastUpdatedTime.Year -gt 2000) {
                $elapsed = ([DateTimeOffset]::UtcNow - $tl.LastUpdatedTime.ToUniversalTime()).TotalSeconds
                if ($elapsed -gt 0 -and $elapsed -lt 3600) {
                    $pos = $pos + $elapsed
                }
            }
            if ($dur -gt 0 -and $pos -gt $dur) { $pos = $dur }
        }
    } catch {}

    $out = [ordered]@{
        ok       = $true
        active   = $true
        app      = $appId
        title    = $title
        artist   = $artist
        album    = $album
        status   = $status
        pos      = [Math]::Round($pos, 1)
        dur      = [Math]::Round($dur, 1)
        canPause = $canPause
        canPlay  = $canPlay
        canNext  = $canNext
        canPrev  = $canPrev
        canStop  = $canStop
        thumb    = $thumb
    }
    Write-Output ($out | ConvertTo-Json -Compress)
} catch {
    Write-EmptyMedia ($_.Exception.Message)
}
