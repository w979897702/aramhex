# PowerShell 7：默认只做本地预演。正式发布用 -Publish，版本号默认读取当前源码。
param(
    [string]$Version,
    [switch]$DryRun,
    [switch]$Publish,
    [string]$PythonExe
)
$ErrorActionPreference = 'Stop'
# 需要区分增量被拦截与普通命令错误，由下方逐个处理退出码。
$PSNativeCommandUseErrorActionPreference = $false
$env:PYTHONUTF8 = '1'
if ($DryRun -and $Publish) { throw '不能同时指定 -DryRun 和 -Publish' }
$root = Split-Path -Parent $PSScriptRoot
$repo = 'w979897702/aramhex'
$buildPython = Join-Path $root '.tools\release-venv\Scripts\python.exe'
$python = if ($PythonExe) { (Get-Command $PythonExe).Source }
          elseif (Test-Path -LiteralPath $buildPython) { $buildPython }
          else { Join-Path $root '.venv\Scripts\python.exe' }

function Invoke-ReleaseGit {
    & git @args
    if ($LASTEXITCODE) { throw "Git 命令失败：git $args" }
}

Push-Location $root
try {
    $current = & $python -c 'import lolhex; print(lolhex.__version__)'
    if ($LASTEXITCODE -or $current -notmatch '^\d+\.\d+\.\d+$') { throw '无法读取正式版本号' }
    if (!$Version) { $Version = $current }
    if ($Version -cne $current) { throw "请求版本 $Version 与源码 $current 不符" }
    $tag = "v$Version"
    $patchTag = "updates-$tag"
    $previous = $null
    if ($Publish) {
        $remote = Invoke-ReleaseGit remote get-url --push origin
        $allowed = @("https://github.com/$repo", "https://github.com/$repo.git", "git@github.com:$repo.git")
        if ($remote -notin $allowed -or (Invoke-ReleaseGit remote get-url origin) -notin $allowed) {
            throw "请先将 origin 指向 $repo"
        }
        gh auth status --hostname github.com
        if ($LASTEXITCODE) { throw '请先登录 GitHub CLI' }
        $head = Invoke-ReleaseGit rev-parse HEAD
        $refs = @(Invoke-ReleaseGit ls-remote origin refs/heads/updates "refs/tags/$patchTag" "refs/tags/$tag" "refs/tags/$tag^{}")
        if ($refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$patchTag") }) {
            throw "增量标签 $patchTag 已存在，请勿重复发布"
        }
        $sourceRef = $refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$tag^{}") }
        if (!$sourceRef) { $sourceRef = $refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$tag") } }
        if ($sourceRef -and ($sourceRef -split '\s+')[0] -ne $head) { throw "$tag 指向其他源码提交" }
        if ($refs -match 'refs/heads/updates$') {
            Invoke-ReleaseGit fetch --no-tags origin refs/heads/updates
            $previous = Invoke-ReleaseGit rev-parse FETCH_HEAD
        }
    } else {
        # 预演不用联网，只读取本地已有的远端跟踪分支。
        $previous = git rev-parse --verify --quiet refs/remotes/origin/updates
    }

    & "$PSScriptRoot\build.ps1" -PythonExe $python
    if ($LASTEXITCODE) { throw '打包失败' }
    $assets = @("build/release/AramHex-Setup-$Version.exe", "build/release/AramHex-Portable-$Version.zip",
                'build/release/SHA256SUMS.txt')
    foreach ($asset in $assets) {
        if (!(Test-Path -LiteralPath $asset -PathType Leaf)) { throw "缺少发布文件 $asset" }
    }
    $patchArgs = @('build/dist/AramHex', $Version, 'build/updates')
    if ($previous -and (Invoke-ReleaseGit ls-tree --name-only $previous -- manifest.json)) {
        Invoke-ReleaseGit show "$($previous):manifest.json" | Set-Content build/prev_manifest.json -Encoding utf8NoBOM
        & $python -m lolhex.patch @patchArgs build/prev_manifest.json
        if ($LASTEXITCODE -eq 2) {
            Write-Warning '底层依赖发生变化，旧版需要全量升级，为后续版本生成新基线。'
            & $python -m lolhex.patch @patchArgs
        }
    } else {
        & $python -m lolhex.patch @patchArgs
    }
    if ($LASTEXITCODE) { throw '生成增量更新失败' }
    if (!$Publish) {
        Write-Host "预演完成，产物在 build/release 和 build/updates，未推送 $tag。"
        return
    }

    # 用独立索引构造 updates 提交，不切换工作分支，也不改用户的暂存区。
    $oldIndex = $env:GIT_INDEX_FILE
    $index = Join-Path $root ("build\updates-index-" + [guid]::NewGuid().ToString('N'))
    try {
        $env:GIT_INDEX_FILE = $index
        $updates = Join-Path $root 'build\updates'
        Invoke-ReleaseGit -c core.autocrlf=false "--work-tree=$updates" add --force --all -- .
        $tree = Invoke-ReleaseGit write-tree
        if (!(Invoke-ReleaseGit ls-tree --name-only $tree -- manifest.json)) { throw '发布目录缺少清单' }
        $parents = if ($previous) { @('-p', $previous) } else { @() }
        $commit = Invoke-ReleaseGit -c 'user.name=AramHex' -c 'user.email=actions@users.noreply.github.com' commit-tree $tree @parents -m "发布 $Version 增量更新"
    } finally {
        $env:GIT_INDEX_FILE = $oldIndex
        Remove-Item -LiteralPath $index -Force -ErrorAction SilentlyContinue
    }
    Invoke-ReleaseGit push --atomic origin "$($commit):refs/heads/updates" "$($commit):refs/tags/$patchTag"
    gh release create $tag --repo w979897702/aramhex --target $head --title "AramHex $tag" --generate-notes @assets
    if ($LASTEXITCODE) { throw "增量文件已推送，请检查 GitHub Release $tag 并补传 build/release 下的产物" }
} finally {
    Pop-Location
}
