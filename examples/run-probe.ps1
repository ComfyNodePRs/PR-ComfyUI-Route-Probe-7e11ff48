# Requires PowerShell 7 or later.
param(
    [Parameter(Mandatory)][uri]$BaseUrl,
    [string]$OutputPath = 'route-probe.png',
    [string]$Payload = 'hello'
)
$ErrorActionPreference = 'Stop'
if ($BaseUrl.Scheme -notin 'http','https') { throw 'Expected an HTTP(S) base URL' }
$headers = @{'X-Comfy-Route-Probe' = 'probe'}
if ($env:COMFY_API_KEY -and !$BaseUrl.IsLoopback) {
    if ($BaseUrl.Scheme -ne 'https') { throw 'A deployment API key requires HTTPS' }
    $headers.Authorization = "Bearer $env:COMFY_API_KEY"
}
$base = $BaseUrl.AbsoluteUri.TrimEnd('/')
$body = Get-Content "$PSScriptRoot/job.json" -Raw | ConvertFrom-Json
$body.workflow.'1'.inputs.payload = $Payload
$job = Invoke-RestMethod "$base/api/v2/jobs" -Method Post -Headers $headers -ContentType application/json -Body ($body | ConvertTo-Json -Depth 10)
Write-Host "Submitted job $($job.id)"
$deadline = [DateTime]::UtcNow.AddMinutes(15)
while ($job.status -in 'queued','pending','running','canceling') {
    if ([DateTime]::UtcNow -gt $deadline) { throw "Timed out waiting for job $($job.id)" }
    Start-Sleep -Seconds 2
    $job = Invoke-RestMethod "$base/api/v2/jobs/$($job.id)" -Headers $headers
}
if ($job.status -ne 'succeeded') { throw "Job $($job.id): $($job.status) $($job.error.message)" }
$file = $job.outputs | Where-Object { $_.node_id -eq '2' -and $_.type -eq 'image' } | Select-Object -First 1
if (!$file) { throw 'SaveImage produced no image in the v2 job output list' }
$url = [uri]::new($BaseUrl, [string]$file.url)
$downloadHeaders = @{}
if ($url.GetLeftPart('Authority') -eq $BaseUrl.GetLeftPart('Authority')) { $downloadHeaders = $headers }
Invoke-WebRequest $url -Headers $downloadHeaders -OutFile $OutputPath
Write-Host "Report saved to $OutputPath"
