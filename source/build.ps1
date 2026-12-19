# Builds "dist\GMod Addon Backup.exe". First run:  pip install pyinstaller
# For a new version, change it in gmod_backup.py and version_info.txt.
Set-Location $PSScriptRoot
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "GMod Addon Backup" `
  --icon icon.ico --add-data "icon.ico;." --version-file version_info.txt app.py
exit $LASTEXITCODE
