Option Explicit

Dim shell, fso, scriptDir, pyScript, objPath, pyExe, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

If WScript.Arguments.Count < 1 Then
    WScript.Quit 0
End If

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyScript = fso.BuildPath(scriptDir, "open_obj_in_blender.py")
objPath = WScript.Arguments(0)

Function FindPython()
    Dim p, dirs, d, subf, cand
    ' 1. Try pythonw.exe / python.exe on PATH
    On Error Resume Next
    If shell.Run("cmd /c where pythonw.exe >nul 2>&1", 0, True) = 0 Then
        FindPython = "pythonw.exe"
        Exit Function
    End If
    If shell.Run("cmd /c where python.exe >nul 2>&1", 0, True) = 0 Then
        FindPython = "python.exe"
        Exit Function
    End If
    On Error GoTo 0

    ' 2. Fallback to Blender's own bundled Python (zero system Python required)
    dirs = Array( _
        "C:\Program Files (x86)\Steam\steamapps\common\Blender", _
        "C:\Program Files\Blender Foundation" _
    )
    For Each d In dirs
        If fso.FolderExists(d) Then
            For Each subf In fso.GetFolder(d).SubFolders
                cand = fso.BuildPath(subf.Path, "python\bin\python.exe")
                If fso.FileExists(cand) Then
                    FindPython = """" & cand & """"
                    Exit Function
                End If
                ' Handle Program Files\Blender Foundation\Blender 5.3\5.3\python\bin\python.exe
                Dim inner
                For Each inner In subf.SubFolders
                    cand = fso.BuildPath(inner.Path, "python\bin\python.exe")
                    If fso.FileExists(cand) Then
                        FindPython = """" & cand & """"
                        Exit Function
                    End If
                Next
            Next
        End If
    Next
    FindPython = "python.exe"
End Function

pyExe = FindPython()
cmd = pyExe & " """ & pyScript & """ """ & objPath & """"
shell.Run cmd, 0, False
