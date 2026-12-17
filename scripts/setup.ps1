#Requires -Version 5.1
<#
.SYNOPSIS
    ets2BetterNavVoice 首次安装 / 一键更新脚本 (Windows)
    - 自动创建 .venv 并安装 Python 依赖（含内置离线 TTS 引擎 sherpa-onnx 与音频播放依赖）
    - 自动探测系统 Node.js (兼容 nvm) 并本地安装 tsx，否则自动下载便携版 Bun 到 .runtime/bun/
    - 拉取只读上游 TruckNav-Sim 到 vendor/TruckNav-Sim/ (支持无 Git 时 ZIP 回退)
    - 仅下载纯路网与城市/公司/货场离线数据到 data/ets2/ (跳过地图渲染瓦片)
    - 可选预下载默认离线中文语音包 (vits-melo-tts-zh_en) 到 models/tts/
    - 辅助部署欧卡 2 scs-telemetry.dll 插件
#>

param(
    [switch]$ForceDataUpdate
)

$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $ProjectRoot ".venv"
$RuntimeDir = Join-Path $ProjectRoot ".runtime"
$VendorDir = Join-Path $ProjectRoot "vendor\TruckNav-Sim"
$BridgeDir = Join-Path $ProjectRoot "bridge"
$DataDir = Join-Path $ProjectRoot "data\ets2"
$ModelsTtsDir = Join-Path $ProjectRoot "models\tts"

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  $Msg" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
}

function Write-Ok([string]$Msg) {
    Write-Host "[OK] $Msg" -ForegroundColor Green
}

function Write-Warn([string]$Msg) {
    Write-Host "[!] $Msg" -ForegroundColor Yellow
}

function Ensure-Dir([string]$Path) {
    if (-not (Test-Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Download-File([string]$Url, [string]$OutFile, [int]$TimeoutSec = 120) {
    Ensure-Dir (Split-Path -Parent $OutFile)
    $tmp = "$OutFile.part"
    if (Test-Path $tmp) { Remove-Item $tmp -Force }
    Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing -TimeoutSec $TimeoutSec
    Move-Item -Path $tmp -Destination $OutFile -Force
}

# =====================================================================
# 1. Python 虚拟环境 (.venv)
# =====================================================================
Write-Step "1/7 配置 Python 虚拟环境 (.venv)"

$PythonCmd = $null
if (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonCmd = "python"
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonCmd = "py"
} else {
    throw "未检测到系统 Python，请先安装 Python 3.10+ 并勾选 Add Python to PATH。"
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "正在创建独立虚拟环境: $VenvDir ..."
    if ($PythonCmd -eq "py") {
        & py -3 -m venv $VenvDir
    } else {
        & python -m venv $VenvDir
    }
    if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败。" }
}

Write-Host "正在安装/更新 Python 依赖（含 sherpa-onnx 离线语音与音频播放依赖）..."
& $VenvPython -m pip install --upgrade pip --quiet
& $VenvPython -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip 安装 Python 依赖失败。" }
Write-Ok "Python 虚拟环境就绪 ($VenvPython)"

# =====================================================================
# 2. 上游只读仓库同步 (vendor/TruckNav-Sim/)
# =====================================================================
Write-Step "2/7 同步上游只读依赖 (vendor/TruckNav-Sim/)"

Ensure-Dir (Join-Path $ProjectRoot "vendor")
$UpstreamRepo = "https://github.com/Rares-Muntean/TruckNav-Sim.git"
$UpstreamZipUrl = "https://github.com/Rares-Muntean/TruckNav-Sim/archive/refs/heads/main.zip"
$HasGit = [bool](Get-Command git -ErrorAction SilentlyContinue)

if ($HasGit) {
    if (Test-Path (Join-Path $VendorDir ".git")) {
        Write-Host "检测到已有 Git 仓库，正在执行只读拉取更新 (git pull)..."
        & git -C $VendorDir pull --ff-only
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "git pull 失败，尝试重置到最新 origin/main..."
            & git -C $VendorDir fetch --depth 1 origin main
            & git -C $VendorDir reset --hard origin/main
        }
    } else {
        if (Test-Path $VendorDir) { Remove-Item $VendorDir -Recurse -Force }
        Write-Host "正在浅克隆上游仓库到 vendor/TruckNav-Sim/ ..."
        & git clone --depth 1 $UpstreamRepo $VendorDir
        if ($LASTEXITCODE -ne 0) { throw "git clone 上游仓库失败。" }
    }
    Write-Ok "上游仓库同步完成 (Git 模式)"
} else {
    Write-Warn "未检测到 git 命令，自动回退为 HTTP 下载 GitHub ZIP 包..."
    $TmpZip = Join-Path $RuntimeDir "trucknav-sim-main.zip"
    $TmpExtract = Join-Path $RuntimeDir "trucknav-extract"
    Ensure-Dir $RuntimeDir
    if (Test-Path $TmpExtract) { Remove-Item $TmpExtract -Recurse -Force }

    Download-File -Url $UpstreamZipUrl -OutFile $TmpZip
    Expand-Archive -Path $TmpZip -DestinationPath $TmpExtract -Force

    $ExtractedRoot = Get-ChildItem -Path $TmpExtract -Directory | Select-Object -First 1
    if (-not $ExtractedRoot) { throw "解压上游 ZIP 失败，未找到根目录。" }
    if (Test-Path $VendorDir) { Remove-Item $VendorDir -Recurse -Force }
    Move-Item -Path $ExtractedRoot.FullName -Destination $VendorDir -Force

    Remove-Item $TmpZip -Force -ErrorAction SilentlyContinue
    Remove-Item $TmpExtract -Recurse -Force -ErrorAction SilentlyContinue
    Write-Ok "上游源码同步完成 (ZIP 回退模式)"
}

# =====================================================================
# 3. TS 运行时探测与绿色回退 (Node + tsx 或 Local Bun)
# =====================================================================
Write-Step "3/7 探测 TypeScript 运行时 & 安装无头算路桥最小依赖"

$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
$NpmCmd = Get-Command npm -ErrorAction SilentlyContinue

if ($NodeCmd -and $NpmCmd) {
    $NodeVer = (& node --version).Trim()
    Write-Ok "检测到系统 Node.js $NodeVer (兼容 nvm)，将使用本地 tsx 运行算路桥"
    Push-Location $BridgeDir
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm install bridge 依赖失败。" }
        & npm install --no-save --no-audit --no-fund tsx
        if ($LASTEXITCODE -ne 0) { throw "安装本地 tsx 失败。" }
    } finally {
        Pop-Location
    }
    Write-Ok "算路桥依赖与本地 tsx 安装完成 (Node $NodeVer + tsx)"
} else {
    Write-Warn "系统 PATH 未检测到 Node.js，将自动下载独立便携版 Bun 到 .runtime/bun/ (不污染全局)"
    $BunDir = Join-Path $RuntimeDir "bun"
    $BunExe = Join-Path $BunDir "bun.exe"
    Ensure-Dir $BunDir

    if (-not (Test-Path $BunExe)) {
        $BunZipUrl = "https://github.com/oven-sh/bun/releases/latest/download/bun-windows-x64.zip"
        $BunZip = Join-Path $RuntimeDir "bun-windows-x64.zip"
        $BunExtract = Join-Path $RuntimeDir "bun-extract"
        if (Test-Path $BunExtract) { Remove-Item $BunExtract -Recurse -Force }

        Write-Host "正在下载便携版 Bun: $BunZipUrl ..."
        Download-File -Url $BunZipUrl -OutFile $BunZip
        Expand-Archive -Path $BunZip -DestinationPath $BunExtract -Force

        $FoundBun = Get-ChildItem -Path $BunExtract -Filter "bun.exe" -Recurse | Select-Object -First 1
        if (-not $FoundBun) { throw "未能从 Bun 压缩包中找到 bun.exe。" }
        Copy-Item -Path $FoundBun.FullName -Destination $BunExe -Force

        Remove-Item $BunZip -Force -ErrorAction SilentlyContinue
        Remove-Item $BunExtract -Recurse -Force -ErrorAction SilentlyContinue
    }

    $BunVer = (& $BunExe --version).Trim()
    Write-Ok "便携版 Bun 就绪: Local Bun $BunVer"

    Push-Location $BridgeDir
    try {
        & $BunExe install
        if ($LASTEXITCODE -ne 0) { throw "Bun 安装 bridge 依赖失败。" }
    } finally {
        Pop-Location
    }
    Write-Ok "算路桥最小依赖安装完成 (Local Bun $BunVer)"
}

# =====================================================================
# 4. 离线纯路网数据包下载 (跳过数百 MB 地图渲染瓦片)
# =====================================================================
Write-Step "4/7 下载 ETS2 离线纯路网数据包 (data/ets2/)"

Ensure-Dir (Join-Path $DataDir "roadnetwork")
Ensure-Dir (Join-Path $DataDir "map-data")

$RequiredFiles = @(
    "roadnetwork/graph.bin",
    "roadnetwork/geometry.bin",
    "map-data/cities.json",
    "map-data/companies.geojson",
    "map-data/scale.json",
    "map-data/yards.geojson"
)
$OptionalFiles = @(
    "map-data/bus-stops.geojson",
    "map-data/RealCompaniesModVanillaMapping.json"
)
$AllTargetFiles = $RequiredFiles + $OptionalFiles

function Test-AllRequiredDataPresent {
    foreach ($rel in $RequiredFiles) {
        $p = Join-Path $DataDir ($rel -replace "/", "\")
        if (-not (Test-Path $p) -or (Get-Item $p).Length -eq 0) {
            return $false
        }
    }
    return $true
}

$NeedDownload = $ForceDataUpdate -or (-not (Test-AllRequiredDataPresent))

if (-not $NeedDownload) {
    Write-Ok "检测到 data/ets2/ 路网数据包已完整缓存，跳过重复下载。"
} else {
    $DirectBase = "https://trucknavapp.com/data/ets2"
    $DirectOk = $true

    Write-Host "尝试按单文件直链下载纯路网数据..."
    foreach ($rel in $RequiredFiles) {
        $dest = Join-Path $DataDir ($rel -replace "/", "\")
        if ((Test-Path $dest) -and (Get-Item $dest).Length -gt 0 -and (-not $ForceDataUpdate)) {
            continue
        }
        try {
            Write-Host "  下载 $rel ..."
            Download-File -Url "$DirectBase/$rel" -OutFile $dest
        } catch {
            Write-Warn "直链不可用 ($rel)，切换至官方 maps-manifest.json 精选解压模式..."
            $DirectOk = $false
            break
        }
    }

    if ($DirectOk) {
        foreach ($rel in $OptionalFiles) {
            $dest = Join-Path $DataDir ($rel -replace "/", "\")
            try { Download-File -Url "$DirectBase/$rel" -OutFile $dest } catch {}
        }
        Write-Ok "纯路网数据包直链下载完成！"
    } else {
        # Fallback: Fetch official maps-manifest.json and extract ONLY pure roadnetwork + map-data files
        $ZipUrls = @()
        $ManifestHash = ""
        try {
            $Manifest = Invoke-RestMethod -Uri "https://trucknavapp.com/maps-manifest.json" -TimeoutSec 20
            if ($Manifest.maps.ets2.urls) {
                $ZipUrls += $Manifest.maps.ets2.urls
            }
            if ($Manifest.maps.ets2.zipSha256) {
                $ManifestHash = [string]$Manifest.maps.ets2.zipSha256
            }
        } catch {
            Write-Warn "获取 maps-manifest.json 失败，使用内置 GitHub Releases 镜像..."
        }
        $ZipUrls += "https://github.com/Rares-Muntean/TruckNav-Maps/releases/download/map-assets/ets2.zip"

        $TmpDataZip = Join-Path $RuntimeDir "ets2_map_data.zip"
        Ensure-Dir $RuntimeDir
        $Downloaded = $false
        foreach ($u in $ZipUrls) {
            try {
                Write-Host "正在下载 ETS2 数据包: $u ..."
                Download-File -Url $u -OutFile $TmpDataZip -TimeoutSec 300
                $Downloaded = $true
                break
            } catch {
                Write-Warn "镜像下载失败: $u，尝试下一个镜像..."
            }
        }
        if (-not $Downloaded) {
            throw "所有 ETS2 路网数据包镜像均下载失败，请检查网络连接。"
        }

        Write-Host "正在仅提取必需的纯路网与城市/公司/货场文件（跳过瓦片文件）..."
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $Zip = [System.IO.Compression.ZipFile]::OpenRead($TmpDataZip)
        try {
            foreach ($entry in $Zip.Entries) {
                $norm = ($entry.FullName -replace "\\", "/").TrimStart("/")
                foreach ($target in $AllTargetFiles) {
                    if ($norm -eq $target -or $norm.EndsWith("/$target")) {
                        $dest = Join-Path $DataDir ($target -replace "/", "\")
                        Ensure-Dir (Split-Path -Parent $dest)
                        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $true)
                        Write-Host "  已提取: $target" -ForegroundColor Gray
                        break
                    }
                }
            }
        } finally {
            $Zip.Dispose()
            Remove-Item $TmpDataZip -Force -ErrorAction SilentlyContinue
        }

        if (-not (Test-AllRequiredDataPresent)) {
            throw "提取完成后仍缺少必需路网文件，请检查数据包完整性。"
        }
        if ($ManifestHash) {
            Set-Content -Path (Join-Path $DataDir ".manifest_hash") -Value $ManifestHash -Encoding UTF8
        }
        Write-Ok "ETS2 离线纯路网数据包准备完成！"
    }
}

# =====================================================================
# 5. 初始化 config.json
# =====================================================================
Write-Step "5/7 检查默认配置文件 (config.json)"
$ConfigPath = Join-Path $ProjectRoot "config.json"
$ExampleConfigPath = Join-Path $ProjectRoot "config.example.json"
if (-not (Test-Path $ConfigPath) -and (Test-Path $ExampleConfigPath)) {
    Copy-Item -Path $ExampleConfigPath -Destination $ConfigPath -Force
    Write-Ok "已生成默认配置文件 config.json"
} else {
    Write-Ok "保留现有配置文件 config.json"
}

# =====================================================================
# 6. 可选预下载默认 sherpa-onnx 离线中文语音包 (models/tts/)
# =====================================================================
Write-Step "6/7 离线中文语音包预下载 (sherpa-onnx -> models/tts/)"

Ensure-Dir $ModelsTtsDir
$DefaultModelId = "vits-melo-tts-zh_en"
$DefaultModelDir = Join-Path $ModelsTtsDir $DefaultModelId
$DefaultModelInstalled = $false
if (Test-Path $DefaultModelDir) {
    $onnxFiles = Get-ChildItem -Path $DefaultModelDir -Filter "*.onnx" -Recurse -ErrorAction SilentlyContinue
    if ($onnxFiles -and $onnxFiles.Count -gt 0) {
        $DefaultModelInstalled = $true
    }
}

if ($DefaultModelInstalled) {
    Write-Ok "检测到默认离线语音包 $DefaultModelId 已安装，跳过重复下载。"
} else {
    Write-Host "内置离线语音引擎 sherpa-onnx 支持纯 CPU 零显存本地合成，推荐预下载默认中文女声包："
    Write-Host "  名称: $DefaultModelId (MeloTTS 中英女声，约 160 MB)" -ForegroundColor Gray
    Write-Host "  跳过也不影响使用，稍后可随时在 TUI 内按 [S] 打开「设置 -> 语音管理」一键下载或切换系统 TTS。" -ForegroundColor Gray
    $dlAns = Read-Host "是否现在预下载默认离线语音包 $DefaultModelId ? [Y/n]"
    if ([string]::IsNullOrWhiteSpace($dlAns) -or $dlAns -match '^[Yy]') {
        $OfficialUrl = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/$DefaultModelId.tar.bz2"
        $MirrorPrefix = ""
        try {
            if (Test-Path $ConfigPath) {
                $cfgObj = Get-Content $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($cfgObj.sherpa_tts -and $cfgObj.sherpa_tts.github_mirror_prefix) {
                    $MirrorPrefix = [string]$cfgObj.sherpa_tts.github_mirror_prefix
                }
            }
        } catch {}

        if ([string]::IsNullOrWhiteSpace($MirrorPrefix)) {
            $userMirror = Read-Host "可选 GitHub 镜像前缀（例如 https://ghfast.top/ ，直接回车使用官方源）"
            if (-not [string]::IsNullOrWhiteSpace($userMirror)) {
                $MirrorPrefix = $userMirror.Trim()
            }
        }

        $ModelUrl = $OfficialUrl
        if (-not [string]::IsNullOrWhiteSpace($MirrorPrefix)) {
            if (-not $MirrorPrefix.EndsWith("/")) { $MirrorPrefix = "$MirrorPrefix/" }
            $ModelUrl = "$MirrorPrefix$OfficialUrl"
        }

        Ensure-Dir $RuntimeDir
        $TmpTar = Join-Path $RuntimeDir "$DefaultModelId.tar.bz2"
        try {
            Write-Host "正在下载离线语音包: $ModelUrl ..."
            Download-File -Url $ModelUrl -OutFile $TmpTar -TimeoutSec 600
            Write-Host "正在解压语音包到 models/tts/ ..."
            $PyExtract = @"
import os, sys, tarfile
tar_path, dest_dir = sys.argv[1], sys.argv[2]
dest_real = os.path.realpath(dest_dir)
with tarfile.open(tar_path, 'r:bz2') as tf:
    for m in tf.getmembers():
        target = os.path.realpath(os.path.join(dest_dir, m.name))
        if not (target == dest_real or target.startswith(dest_real + os.sep)):
            raise RuntimeError(f'Unsafe path in archive: {m.name}')
    tf.extractall(dest_dir)
"@
            & $VenvPython -c $PyExtract $TmpTar $ModelsTtsDir
            if ($LASTEXITCODE -ne 0) { throw "解压 $DefaultModelId.tar.bz2 失败。" }
            Write-Ok "默认离线语音包 $DefaultModelId 已安装完成！首次启动即可离线语音导航。"
        } catch {
            Write-Warn "离线语音包预下载/解压未完成：$($_.Exception.Message)"
            Write-Warn "不影响安装，稍后可在 TUI 中按 [S] -> 语音管理 配置镜像并重试下载。"
        } finally {
            Remove-Item $TmpTar -Force -ErrorAction SilentlyContinue
        }
    } else {
        Write-Warn "已跳过默认语音包预下载，稍后可在 TUI 按 [S] -> 语音管理 一键下载。"
    }
}

# =====================================================================
# 7. 欧卡 2 遥测插件 (scs-telemetry.dll) 部署辅助
# =====================================================================
Write-Step "7/7 欧卡 2 遥测插件部署辅助 (scs-telemetry.dll)"

$SourceDll = Join-Path $VendorDir "electron\bin\scs-telemetry.dll"
if (-not (Test-Path $SourceDll)) {
    Write-Warn "未在 vendor/TruckNav-Sim/electron/bin/ 中找到 scs-telemetry.dll，跳过插件部署。"
} else {
    $CandidateRoots = New-Object System.Collections.Generic.List[string]
    # Read Steam path from registry and parse libraryfolders.vdf
    try {
        $SteamPath = (Get-ItemProperty -Path "HKCU:\Software\Valve\Steam" -Name "SteamPath" -ErrorAction SilentlyContinue).SteamPath
        if ($SteamPath) {
            $SteamPath = $SteamPath -replace "/", "\"
            $CandidateRoots.Add($SteamPath)
            $VdfPath = Join-Path $SteamPath "steamapps\libraryfolders.vdf"
            if (Test-Path $VdfPath) {
                $VdfContent = Get-Content $VdfPath -Raw
                $Matches = [regex]::Matches($VdfContent, '"path"\s+"([^"]+)"')
                foreach ($m in $Matches) {
                    $lib = ($m.Groups[1].Value -replace "\\\\", "\")
                    if ($lib -and -not $CandidateRoots.Contains($lib)) {
                        $CandidateRoots.Add($lib)
                    }
                }
            }
        }
    } catch {}

    foreach ($fallback in @("C:\Program Files (x86)\Steam", "C:\SteamLibrary", "D:\SteamLibrary", "E:\SteamLibrary", "F:\SteamLibrary")) {
        if (-not $CandidateRoots.Contains($fallback)) { $CandidateRoots.Add($fallback) }
    }

    $FoundEts2Dir = $null
    foreach ($root in $CandidateRoots) {
        $ets2 = Join-Path $root "steamapps\common\Euro Truck Simulator 2"
        if (Test-Path (Join-Path $ets2 "bin\win_x64")) {
            $FoundEts2Dir = $ets2
            break
        }
    }

    if ($FoundEts2Dir) {
        $PluginsDir = Join-Path $FoundEts2Dir "bin\win_x64\plugins"
        Write-Host "已自动检测到欧卡 2 安装目录:" -ForegroundColor Green
        Write-Host "  $FoundEts2Dir"
        $ans = Read-Host "是否立即将 scs-telemetry.dll 复制到 $PluginsDir ? [Y/n]"
        if ([string]::IsNullOrWhiteSpace($ans) -or $ans -match '^[Yy]') {
            Ensure-Dir $PluginsDir
            Copy-Item -Path $SourceDll -Destination (Join-Path $PluginsDir "scs-telemetry.dll") -Force
            Write-Ok "已成功部署 scs-telemetry.dll！首次进游戏弹窗提示启用 SDK 插件时请点确定。"
        } else {
            Write-Warn "已跳过自动部署，可随时手动复制 $SourceDll 到游戏的 bin\win_x64\plugins\ 目录。"
        }
    } else {
        Write-Warn "未能自动检测到 Euro Truck Simulator 2 安装目录。"
        $CustomDir = Read-Host "请粘贴欧卡 2 根目录路径（例如 D:\SteamLibrary\steamapps\common\Euro Truck Simulator 2），或直接回车跳过"
        if (-not [string]::IsNullOrWhiteSpace($CustomDir)) {
            $CustomDir = $CustomDir.Trim('"').Trim()
            $PluginsDir = Join-Path $CustomDir "bin\win_x64\plugins"
            if (Test-Path (Join-Path $CustomDir "bin\win_x64")) {
                Ensure-Dir $PluginsDir
                Copy-Item -Path $SourceDll -Destination (Join-Path $PluginsDir "scs-telemetry.dll") -Force
                Write-Ok "已成功部署 scs-telemetry.dll 到 $PluginsDir"
            } else {
                Write-Warn "路径下未找到 bin\win_x64 目录，请稍后手动复制: $SourceDll"
            }
        } else {
            Write-Host "手动部署说明：将以下文件复制到游戏目录的 bin\win_x64\plugins\ 下即可："
            Write-Host "  $SourceDll" -ForegroundColor Yellow
        }
    }
}
