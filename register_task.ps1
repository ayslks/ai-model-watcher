$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonWCmd = Get-Command pythonw -ErrorAction SilentlyContinue
if (-not $PythonWCmd) {
    Write-Error "未在 PATH 中找到 pythonw.exe，请先安装 Python 或将其加入环境变量。"
    exit 1
}
$PythonW = $PythonWCmd.Source
$Watcher = Join-Path $ScriptDir "watcher.py"
$TaskName = "AI-Model-Watcher-Hourly"

if (-not (Test-Path (Join-Path $ScriptDir ".env"))) {
    Write-Warning "请先将 .env.example 复制为 .env，并填写 SMTP 邮箱地址和授权码，再运行此脚本。"
    exit 1
}

$Action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$Watcher`"" -WorkingDirectory $ScriptDir
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 3)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Write-Host "已注册 Windows 计划任务：$TaskName（每小时静默运行一次）"
Write-Host "如需取消：Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
