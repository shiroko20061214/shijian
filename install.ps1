#requires -Version 5.1
<#
  拾笺（Shijian）一键安装
  下载成品到 %LOCALAPPDATA%\Shijian\Shijian.exe，并打印 MCP 配置。
  用法：irm https://raw.githubusercontent.com/shiroko20061214/shijian/main/install.ps1 | iex
#>
$ErrorActionPreference = 'Stop'

$repo = 'shiroko20061214/shijian'
$name = 'Shijian.exe'
$destDir = Join-Path $env:LOCALAPPDATA 'Shijian'
$dest = Join-Path $destDir $name
$url = "https://raw.githubusercontent.com/$repo/main/dist/$name"

New-Item -ItemType Directory -Force -Path $destDir | Out-Null

Write-Host "下载 $url" -ForegroundColor Cyan
$tmp = "$dest.download"
try {
    Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing
} catch {
    # 老系统 TLS 1.2
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing
}

$size = (Get-Item $tmp).Length
if ($size -lt 5MB) { throw "下载不完整（$size 字节）" }

if (Test-Path $dest) {
    $bak = "$dest.bak"
    Move-Item $dest $bak -Force -ErrorAction SilentlyContinue
}
Move-Item $tmp $dest -Force

Write-Host "已安装：$dest（$([math]::Round($size/1MB,1)) MB）" -ForegroundColor Green

$cfg = @"
{
  "mcpServers": {
    "shijian": {
      "command": "$($dest.Replace('\','\\'))",
      "args": ["--mcp"]
    }
  }
}
"@
Write-Host ""
Write-Host "MCP 配置（粘到你的 AI 客户端）：" -ForegroundColor Yellow
Write-Host $cfg
Write-Host "本机 API：设置 → AI 接口，或  `"$dest`" --api 8737"
Write-Host "完整说明：https://github.com/$repo/blob/main/mcp/README.md"
