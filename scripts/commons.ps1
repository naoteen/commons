$ErrorActionPreference = 'Stop'
$commonsRoot = Split-Path -Parent $PSScriptRoot
$commonsPython = Join-Path $commonsRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $commonsPython)) {
    throw "専用venvが見つかりません。RUNBOOK.mdの環境構築手順を参照してください。"
}
Push-Location -LiteralPath $commonsRoot
try {
    & $commonsPython -I -X utf8 -c 'import runpy, sys; sys.path.insert(0, "src"); runpy.run_module("commons", run_name="__main__")' @args
    $commonsExit = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $commonsExit
