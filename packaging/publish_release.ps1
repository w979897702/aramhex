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

function Invoke-Signing {
    try {
        $env:ARAMHEX_SIGNING_KEY = $signingKey
        & $python packaging/sign_release.py @args
        if ($LASTEXITCODE) { throw '签名或验签失败' }
    } finally {
        $env:ARAMHEX_SIGNING_KEY = $null
    }
}

function Assert-CleanSource {
    if ((Invoke-ReleaseGit status --porcelain --untracked-files=normal) -or
        (Invoke-ReleaseGit rev-parse HEAD) -ne $head) { throw '正式发布要求工作树干净且源码提交未改变' }
}

function Test-DraftAssets {
    $download = Join-Path $root ("build\verify-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $download | Out-Null
    try {
        foreach ($asset in $assets) {
            $name = Split-Path $asset -Leaf
            gh release download $tag --repo $repo --dir $download --pattern $name
            if ($LASTEXITCODE) { throw "草稿附件缺失或无法下载：$name" }
            if (!$resume -and (Get-FileHash $asset).Hash -ne (Get-FileHash (Join-Path $download $name)).Hash) {
                throw "草稿附件与本地不符：$name"
            }
        }
        $check = @('--verify', $download, $Version)
        if ($resume) { $check += @('--commit', $previous, '--source', $head) }
        & $python packaging/sign_release.py @check
        if ($LASTEXITCODE) { throw '草稿签名或内容核验失败' }
    } finally {
        # 只清理本轮新建的核验目录，包括下载中断留下的临时文件。
        Remove-Item -LiteralPath $download -Recurse -Force
    }
}

$signingKey = $env:ARAMHEX_SIGNING_KEY
$env:ARAMHEX_SIGNING_KEY = $null
$originalEncoding = [Console]::OutputEncoding
Push-Location $root
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $head = Invoke-ReleaseGit rev-parse HEAD
    if ($Publish) {
        Assert-CleanSource
        Invoke-Signing --check
    }
    $current = & $python -c 'import lolhex; print(lolhex.__version__)'
    if ($LASTEXITCODE -or $current -notmatch '^\d+\.\d+\.\d+$') { throw '无法读取正式版本号' }
    if (!$Version) { $Version = $current }
    if ($Version -cne $current) { throw "请求版本 $Version 与源码 $current 不符" }
    $tag = "v$Version"
    $patchTag = "updates-$tag"
    $previous = $null
    $resume = $false
    $releaseOut = Join-Path $root "build/release/$tag"
    $assets = @("$releaseOut/AramHex-Setup-$Version.exe", "$releaseOut/AramHex-Portable-$Version.zip",
                "$releaseOut/SHA256SUMS.txt", "$releaseOut/SHA256SUMS.txt.sig")
    if ($Publish) {
        $remote = Invoke-ReleaseGit remote get-url --push origin
        $allowed = @("https://github.com/$repo", "https://github.com/$repo.git", "git@github.com:$repo.git")
        if ($remote -notin $allowed -or (Invoke-ReleaseGit remote get-url origin) -notin $allowed) {
            throw "请先将 origin 指向 $repo"
        }
        gh auth status --hostname github.com
        if ($LASTEXITCODE) { throw '请先登录 GitHub CLI' }
        $refs = @(Invoke-ReleaseGit ls-remote origin refs/heads/updates "refs/tags/$patchTag" "refs/tags/$tag" "refs/tags/$tag^{}")
        $publishedPatch = $refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$patchTag") }
        $sourceRef = $refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$tag^{}") }
        if (!$sourceRef) { $sourceRef = $refs | Where-Object { $_ -and $_.EndsWith("refs/tags/$tag") } }
        if ($sourceRef -and ($sourceRef -split '\s+')[0] -ne $head) { throw "$tag 指向其他源码提交" }
        if ($refs -match 'refs/heads/updates$') {
            Invoke-ReleaseGit fetch --no-tags origin refs/heads/updates
            $previous = Invoke-ReleaseGit rev-parse FETCH_HEAD
        }
        $releaseList = gh release list --repo $repo --limit 100 --json tagName,isDraft
        if ($LASTEXITCODE) { throw '无法查询已有发布' }
        $draft = @(($releaseList | ConvertFrom-Json) | Where-Object { $_.tagName -ceq $tag })
        if ($draft.Count -gt 1) { throw "$tag 对应多个发布记录，请先核对草稿" }
        if ($draft.Count -eq 1) {
            if (!$draft[0].isDraft) { throw "$tag 已经发布，拒绝重复发布" }
            $target = gh release view $tag --repo $repo --json targetCommitish --jq .targetCommitish
            if ($LASTEXITCODE -or $target -ne $head) { throw '草稿对应其他源码提交，禁止覆盖' }
        }
        if ($publishedPatch) {
            if ($draft.Count -ne 1 -or ($publishedPatch -split '\s+')[0] -ne $previous) {
                throw '增量标签已存在但没有匹配的当前草稿，禁止覆盖'
            }
            $resume = $true
            Test-DraftAssets
            Assert-CleanSource
            gh release edit $tag --repo $repo --draft=false
            if ($LASTEXITCODE) { throw '补发失败，可再次执行 -Publish' }
            return
        }
        if ($previous) {
            $oldVersion = ((Invoke-ReleaseGit show "$($previous):manifest.json") | ConvertFrom-Json).version
            if (!$oldVersion -or [version]$oldVersion -ge [version]$Version) { throw '拒绝倒退或重复更新版本' }
        }
    } else {
        # 预演不用联网，只读取本地已有的远端跟踪分支。
        $previous = git rev-parse --verify --quiet refs/remotes/origin/updates
    }

    & "$PSScriptRoot\build.ps1" -PythonExe $python -ReleaseOut $releaseOut
    if ($LASTEXITCODE) { throw '打包失败' }
    foreach ($asset in $assets[0..2]) {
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
    $mode = if ($Publish) { '--sign' } else { '--dry-run' }
    Invoke-Signing $mode --source $head build/updates/manifest.json $assets[2]
    if (!$Publish) {
        Write-Host "预演完成，产物在 $releaseOut 和 build/updates，未推送 $tag。"
        return
    }

    Assert-CleanSource
    if ($draft.Count -eq 0) {
        gh release create $tag --repo $repo --draft --target $head --title "AramHex $tag" --generate-notes
        if ($LASTEXITCODE) { throw '创建发布草稿失败' }
    }
    gh release upload $tag --repo $repo --clobber @assets
    if ($LASTEXITCODE) { throw '草稿上传失败，可再次执行 -Publish' }
    Test-DraftAssets
    Assert-CleanSource

    # 用独立索引构造 updates 提交，不切换工作分支，也不改用户的暂存区。
    $oldIndex = $env:GIT_INDEX_FILE
    $index = Join-Path $root ("build\updates-index-" + [guid]::NewGuid().ToString('N'))
    try {
        $env:GIT_INDEX_FILE = $index
        $updates = Join-Path $root 'build\updates'
        $gitDir = Invoke-ReleaseGit rev-parse --absolute-git-dir
        Invoke-ReleaseGit -C $updates "--git-dir=$gitDir" -c core.autocrlf=false "--work-tree=$updates" add --force --all -- .
        $tree = Invoke-ReleaseGit write-tree
        if (!(Invoke-ReleaseGit ls-tree --name-only $tree -- manifest.json)) { throw '发布目录缺少清单' }
        # 不指定父提交，历史版本由独立标签保留。
        $commit = Invoke-ReleaseGit -c 'user.name=AramHex' -c 'user.email=actions@users.noreply.github.com' commit-tree $tree -m "发布 $Version 增量更新"
    } finally {
        $env:GIT_INDEX_FILE = $oldIndex
        Remove-Item -LiteralPath $index -Force -ErrorAction SilentlyContinue
    }
    Invoke-ReleaseGit push --atomic "--force-with-lease=refs/heads/updates:$previous" origin "$($commit):refs/heads/updates" "$($commit):refs/tags/$patchTag"
    gh release edit $tag --repo $repo --draft=false
    if ($LASTEXITCODE) { throw "已上传并推送增量，重新执行 -Publish 可核验并补发 $tag" }
} finally {
    Pop-Location
    [Console]::OutputEncoding = $originalEncoding
    $env:ARAMHEX_SIGNING_KEY = $signingKey
}
