@echo off
set "IDF_TOOLS_PATH=E:\Espressif"
call "E:\Espressif\esp-idf\export.bat"
cd /d "E:\Vli\PROJECTS\Project 2 - wifi sensing\firmware\esp-csi\examples\get-started\csi_recv_router"
echo [*] Building csi_recv_router firmware...
idf.py build
echo [*] Flashing csi_recv_router firmware to Ahmed Board...
idf.py -p COM4 flash
