Unicode True
ManifestSupportedOS all
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
Name "InternAgent"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\InternAgent"
BrandingText "InternAgent  ${VERSION}"
SetCompressor /SOLID lzma
SetCompressorDictSize 8
ShowInstDetails nevershow
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\InternAgent"
!define MUI_WELCOMEPAGE_TITLE "安装 InternAgent"
!define MUI_WELCOMEPAGE_TEXT "本地实习搜索与求职进度看板$\r$\n$\r$\n包含 Python、Node.js 和 Bun。安装到当前用户目录，支持离线安装。$\r$\n$\r$\n升级前请先退出 InternAgent。升级和卸载都会保留本机岗位库、个人资料和搜索偏好。"
!define MUI_FINISHPAGE_RUN "$INSTDIR\InternAgent.exe"
!define MUI_FINISHPAGE_RUN_TEXT "立即打开求职看板"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Var Mutex
!macro RequireClosed
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\InternAgent.Desktop") p .r0 ?e'
  Pop $1
  StrCpy $Mutex $0
  ${If} $1 == 183
  ${OrIf} $0 == 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "请先关闭 InternAgent 和其他安装窗口，再重试。" /SD IDOK
    Abort
  ${EndIf}
!macroend

Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK "此安装包需要 Windows 10 或 11 的 64 位系统。" /SD IDOK
    Abort
  ${EndIf}
  !insertmacro RequireClosed
FunctionEnd

Function un.onInit
  !insertmacro RequireClosed
FunctionEnd

Section
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  SetOverwrite on
  File /r "${PAYLOAD}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$INSTDIR\cv"
  CreateDirectory "$INSTDIR\documents"
  ${If} $INSTDIR == "$LOCALAPPDATA\Programs\InternAgent"
    CreateShortcut "$DESKTOP\InternAgent.lnk" "$INSTDIR\InternAgent.exe"
    CreateShortcut "$SMPROGRAMS\InternAgent.lnk" "$INSTDIR\InternAgent.exe"
    WriteRegStr HKCU "${KEY}" "DisplayName" "InternAgent"
    WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\InternAgent.exe"
    WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
  ${EndIf}
  System::Call 'kernel32::CloseHandle(p $Mutex)'
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  ReadRegStr $0 HKCU "${KEY}" "InstallLocation"
  ${If} $INSTDIR == $0
    Delete "$DESKTOP\InternAgent.lnk"
    Delete "$SMPROGRAMS\InternAgent.lnk"
    DeleteRegKey HKCU "${KEY}"
  ${EndIf}
  ; Only delete shipped files and empty directories.
  !include "${MANIFEST}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR\cv"
  RMDir "$INSTDIR\documents"
  RMDir "$INSTDIR"
SectionEnd
