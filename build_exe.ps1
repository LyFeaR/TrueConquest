$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$iconPath = Join-Path $projectRoot "assets\trueconquest.ico"

Set-Location $projectRoot

if (-not (Test-Path $venvPython)) {
    & python -m venv (Join-Path $projectRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Não foi possível criar o ambiente virtual do build."
    }
}

& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "Não foi possível atualizar o pip no ambiente de build."
}

& $venvPython -m pip install -r (Join-Path $projectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Não foi possível instalar as dependências do aplicativo."
}

& $venvPython -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --icon $iconPath `
    --add-data "$iconPath;assets" `
    --name TrueConquest `
    --collect-all google.genai `
    --collect-all google.auth `
    --exclude-module google.genai.tests `
    --distpath (Join-Path $projectRoot "dist") `
    --workpath (Join-Path $projectRoot "build") `
    (Join-Path $projectRoot "guia_conquistas.py")

if ($LASTEXITCODE -ne 0) {
    throw "O build do TrueConquest falhou."
}

Write-Host "Executável criado em: $(Join-Path $projectRoot 'dist\TrueConquest.exe')"
