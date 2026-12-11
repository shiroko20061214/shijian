param(
    [string]$Python = "python",
    [string]$OutputDir = (Join-Path $PSScriptRoot "dist"),
    [string]$WorkDir = (Join-Path $PSScriptRoot "build-desktop")
)
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    # ── 前端语法检查：JS 有语法错误会导致整个界面失灵（所有按钮无响应）
    $node = (Get-Command node -ErrorAction SilentlyContinue).Source
    if (-not $node -and (Test-Path "C:\Program Files\nodejs\node.exe")) {
        $node = "C:\Program Files\nodejs\node.exe"
    }
    if ($node) {
        & $node --check "ntqq\ui\app.js"
        if ($LASTEXITCODE -ne 0) { throw "app.js 语法检查失败，界面会整片失灵，已中止打包。" }
        Write-Host "app.js 语法检查通过"
    } else {
        Write-Warning "未找到 node，跳过 app.js 语法检查"
    }

    # ── Python 语法检查
    & $Python -m py_compile (Get-ChildItem "ntqq\*.py" | ForEach-Object { $_.FullName })
    if ($LASTEXITCODE -ne 0) { throw "Python 语法检查失败。" }

    & $Python -m PyInstaller --noconfirm --clean --distpath $OutputDir --workpath $WorkDir Shijian.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed ($LASTEXITCODE)" }

    $exe = Join-Path $OutputDir "Shijian.exe"
    $result = Start-Process -FilePath $exe -ArgumentList "--self-test" -WindowStyle Hidden -Wait -PassThru
    if ($result.ExitCode -ne 0) { throw "Packaged self-test failed ($($result.ExitCode))" }
    Get-Item -LiteralPath $exe | Select-Object FullName, Length
} finally { Pop-Location }
