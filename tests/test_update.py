"""更新检查模块：三层检测（Release / main 提交 / 幽灵版本）、通道复用、失败降级。"""

import re
from pathlib import Path

import pytest

from wbspy import __version__, update


@pytest.fixture(autouse=True)
def _isolated_best_ip(monkeypatch, tmp_path):
    """优选缓存落盘隔离：任何测试都不得读写真实 ~/.wbspy/github_best.json。

    v0.2.68 的「上次优选」缓存会把成功通道写进真实用户目录，紧随其后的
    候选排序测试会读到上一条测试留下的 IP（198.51.100.9 抢占 DoH 首位），
    导致 CI 必挂。统一重定向到本测试的临时目录。
    """
    monkeypatch.setattr(update, "BEST_IP_FILE", tmp_path / "github_best.json")


def test_vtuple_variants():
    assert update._vtuple("0.2.0") == (0, 2, 0)
    assert update._vtuple("v0.10.3") == (0, 10, 3)
    assert update._vtuple("0.3.0-rc1") == (0, 3, 0)
    assert update._vtuple("") == (0,)
    assert update._vtuple("1") > update._vtuple("0.9.9")


class _FakeResp:
    """str → 当作 release tag 构造响应；dict/list → 直接作为 JSON 响应。"""

    def __init__(self, payload, ok=True, status=200):
        self.ok, self.status = ok, status
        if isinstance(payload, str):
            payload = {"tag_name": payload, "html_url": "https://x/r/1",
                       "body": "- 修复若干问题"}
        self._payload = payload
        import json as _json
        self.data = _json.dumps(payload).encode()

    def json(self):
        return self._payload


CUR_TAG = "v" + __version__          # 动态跟随当前版本，发版后 mock 仍自洽


def _fake_github(tag=None, tags=None, main_sha=None, fail=()):
    tag = tag or CUR_TAG
    """按请求路径打桩 releases/latest / tags / commits/main 三端点。"""
    tags = tags if tags is not None else [tag]

    def fake_get(url, **k):
        path = url.split("api.github.com")[-1]
        if "releases/latest" in path:
            if "release" in fail:
                raise ConnectionError("refused")
            return _FakeResp(tag)
        if "/tags" in path:
            if "tags" in fail:
                raise ConnectionError("refused")
            return _FakeResp([{"name": t} for t in tags])
        if "/commits/main" in path:
            if "commits" in fail:
                raise ConnectionError("refused")
            return _FakeResp({"sha": main_sha} if main_sha else {"sha": ""})
        raise AssertionError("意外端点 " + url)

    return fake_get


# -- 基础：Release 对比与网络降级 --------------------------------------------

def test_check_update_no_newer_release(monkeypatch):
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tag="v0.2.1"))
    r = update.check_update()
    assert r["ok"] and not r["update_available"] and r["latest"] == "0.2.1"


def test_check_update_newer_release(monkeypatch):
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tag="v0.3.0"))
    r = update.check_update()
    assert r["ok"] and r["update_available"]
    assert "修复" in r["notes"] and r["url"] == "https://x/r/1"


def test_direct_blocked_and_no_fallbacks(monkeypatch):
    """直连失败且无候选 IP（DoH 均不通、内置表置空）→ 优雅降级。"""
    def blocked(*a, **k):
        raise ConnectionError("DNS 污染")
    monkeypatch.setattr(update.requests, "get", blocked)
    monkeypatch.setattr(update, "FALLBACK_IPS", [])
    monkeypatch.setattr(update, "DOH_SERVERS", [])
    r = update.check_update()
    assert not r["ok"] and r["current"] == __version__
    assert "均不可达" in r["error"] and "直连" in r["error"] and r["url"]


def test_direct_blocked_ip_fallback_success(monkeypatch):
    """直连失败 → 候选 IP 池的第一个 IP 直连成功（打桩 _pool_request）。"""
    def blocked(*a, **k):
        raise ConnectionError("blocked")
    monkeypatch.setattr(update.requests, "get", blocked)
    monkeypatch.setattr(update, "_candidate_ips",
                        lambda *a: [("198.51.100.9", "测试通道")])
    monkeypatch.setattr(update, "STAGGER_SEC", 0)
    monkeypatch.setattr(update, "_pool_request",
                        lambda ip, host, path, t: _FakeResp("v9.9.9"))
    r = update.check_update()
    assert r["ok"] and r["latest"] == "9.9.9" and r["update_available"]


def test_doh_parse_and_stagger_in_candidates(monkeypatch):
    """DoH 返回的 IP 应进入候选列表且排在内置表之前。"""
    monkeypatch.setattr(update, "_doh_resolve",
                        lambda ip, host, name: ["203.0.113.7"])
    monkeypatch.setattr(update, "STAGGER_SEC", 0)
    cands = update._candidate_ips()
    assert cands[0] == ("203.0.113.7", "DoH dns.alidns.com")
    assert any(ip == "140.82.112.6" for ip, _ in cands)


# -- 三层检测：幽灵版本与 main 提交 ------------------------------------------

def test_ghost_version_flagged(monkeypatch):
    """本地版本号不在远端 tags → ghost=True（0.2.4 幽灵版本正是此场景）。"""
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tag="v0.2.12", tags=["v0.2.12", "v0.2.11"]))
    r = update.check_update()
    assert r["ok"] and r["ghost"] is True


def test_published_version_not_ghost(monkeypatch):
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tags=[CUR_TAG, "v0.2.1"]))
    r = update.check_update()
    assert r["ok"] and r["ghost"] is False


def test_aux_endpoints_fail_gracefully(monkeypatch):
    """tags/commits 不可达 → ghost/main_sync 降级为未知，主结果不受影响。"""
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(fail=("tags", "commits")))
    r = update.check_update()
    assert r["ok"] and r["ghost"] is None and r["main_sync"] == "unknown"


def test_main_ahead_detected(monkeypatch):
    """git 安装且本地 HEAD ≠ 远端 main → main_sync='ahead'（有未发版修复）。"""
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tags=[CUR_TAG],
                                     main_sha="abcdef1234567890"))
    monkeypatch.setattr(update, "_local_head", lambda *a, **k: "1110000")
    r = update.check_update()
    assert r["main_sync"] == "ahead" and r["main_commit"] == "abcdef1"
    assert r["local_commit"] == "1110000"


def test_main_same_when_synced(monkeypatch):
    monkeypatch.setattr(update.requests, "get",
                        _fake_github(tags=[CUR_TAG],
                                     main_sha="abcdef1"))
    monkeypatch.setattr(update, "_local_head", lambda *a, **k: "abcdef1")
    r = update.check_update()
    assert r["main_sync"] == "same" and r["ghost"] is False


def test_channel_reused_for_aux_requests(monkeypatch):
    """release 探测成功后，tags/commits 复用同一通道，不再重复探测。"""
    calls = []

    def fake_get(url, **k):
        calls.append(url)
        if "/tags" in url:
            return _FakeResp([{"name": CUR_TAG}])
        if "/commits/main" in url:
            return _FakeResp({"sha": "aabbccddeeff"})
        return _FakeResp(CUR_TAG)

    def no_probe(*a, **k):
        raise AssertionError("通道已建立后不应再探测候选 IP")

    monkeypatch.setattr(update.requests, "get", fake_get)
    monkeypatch.setattr(update, "_candidate_ips", no_probe)
    r = update.check_update()
    assert r["ok"] and len(calls) == 3
    assert r["ghost"] is False and r["main_commit"] == "aabbccd"


# -- 本地 HEAD 读取（只读 .git 文件，不执行 git 命令）------------------------

def test_local_head_reads_git_files(tmp_path):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text(
        "0123456789abcdef0123456789abcdef01234567\n")
    assert update._local_head(tmp_path) == "0123456"


def test_local_head_packed_refs_fallback(tmp_path):
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "packed-refs").write_text(
        "# pack-refs with: peeled fully-peeled sorted \n"
        "fedcba9876543210fedcba9876543210fedcba98 refs/heads/main\n")
    assert update._local_head(tmp_path) == "fedcba9"


def test_local_head_detached(tmp_path):
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("0123456789abcdef\n")
    assert update._local_head(tmp_path) == "0123456"


def test_local_head_none_without_git(tmp_path):
    assert update._local_head(tmp_path) is None


# -- 版本号单一事实源守卫 ------------------------------------------------------

def test_version_single_source():
    """__version__ 必须转发 _version.py（教训：双处硬编码，升版只改一半，
    0.2.5~0.2.12 运行时始终自报 0.2.4）。"""
    import wbspy
    src = (Path(wbspy.__file__).parent / "_version.py").read_text()
    m = re.search(r'__version__\s*=\s*"([^"]+)"', src)
    assert m and m.group(1) == wbspy.__version__


def test_pyproject_reads_dynamic_version():
    """pyproject.toml 不得再硬编码 version 行（单一事实源守卫）。"""
    root = Path(update.__file__).resolve().parents[1]
    text = (root / "pyproject.toml").read_text()
    assert 'dynamic = ["version"]' in text
    assert not re.search(r'^version\s*=\s*"', text, re.M)


# -- _HostsGuard：写 hosts / 还原 / 无权限降级 ---------------------------------

def test_hosts_guard_writes_and_restores(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    monkeypatch.setattr(update, "HOSTS_PATH", hosts)
    with update._HostsGuard([("1.2.3.4", "github.com"),
                             ("5.6.7.8", "codeload.github.com")]) as g:
        assert g.active
        text = hosts.read_text(encoding="utf-8")
        assert "1.2.3.4 github.com" in text and "5.6.7.8 codeload.github.com" in text
        assert "127.0.0.1 localhost" in text          # 原内容保留
    assert hosts.read_text(encoding="utf-8") == "127.0.0.1 localhost\n"


def test_hosts_guard_restores_on_crash(tmp_path, monkeypatch):
    """中途抛异常也必须还原（finally 语义）——「没完成就清 hosts」绝不允许。"""
    hosts = tmp_path / "hosts"
    hosts.write_text("origin\n", encoding="utf-8")
    monkeypatch.setattr(update, "HOSTS_PATH", hosts)
    with pytest.raises(RuntimeError):
        with update._HostsGuard([("1.2.3.4", "github.com")]):
            assert "1.2.3.4" in hosts.read_text(encoding="utf-8")
            raise RuntimeError("boom")
    assert hosts.read_text(encoding="utf-8") == "origin\n"


def test_hosts_guard_degrades_without_permission(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"
    hosts.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(update, "HOSTS_PATH", hosts)
    monkeypatch.setattr(update.os, "access", lambda *a, **k: False)
    with update._HostsGuard([("1.2.3.4", "github.com")]) as g:
        assert not g.active
        assert hosts.read_text(encoding="utf-8") == "x\n"   # 没动


# -- 原子切换：临时目录校验 + 同盘 swap + 中断自愈 -----------------------------

def _fake_tar(tmp_path, version="9.9.9"):
    """构造一个合法的源码包（含 _version.py）。"""
    import tarfile, io
    src = tmp_path / "src"
    (src / "wbspy").mkdir(parents=True)
    (src / "wbspy" / "_version.py").write_text(f'__version__ = "{version}"\n')
    (src / "app.txt").write_text("new\n")
    tar_path = tmp_path / "pkg.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(src, arcname="wbspy-main")
    return tar_path


def _fake_repo(tmp_path):
    repo = tmp_path / "wbspy"
    repo.mkdir()
    (repo / "wbspy").mkdir()
    (repo / "wbspy" / "_version.py").write_text('__version__ = "0.0.1"\n')
    (repo / "old.txt").write_text("old\n")
    gitdir = repo / ".git"
    gitdir.mkdir()
    (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
    return repo


def test_apply_tarball_atomic_swap(tmp_path):
    repo = _fake_repo(tmp_path)
    tar = _fake_tar(tmp_path)
    update._apply_tarball(tar, "v9.9.9", repo, strict=True, ref=None)
    assert (repo / "app.txt").read_text() == "new\n"
    assert (repo / "wbspy" / "_version.py").read_text().strip().endswith('"9.9.9"')
    assert (repo / ".git" / "HEAD").exists()          # .git 保留
    assert not (repo / "old.txt").exists()            # 旧文件不残留（整目录切换）
    assert not list(tmp_path.glob("*.update-backup"))
    assert not list(tmp_path.glob("*.update-staging"))


def test_apply_tarball_strict_reject_keeps_repo(tmp_path):
    """版本校验不过 → 抛错且项目目录一个字节没动（A 段隔离）。"""
    repo = _fake_repo(tmp_path)
    tar = _fake_tar(tmp_path, version="1.2.3")
    with pytest.raises(RuntimeError):
        update._apply_tarball(tar, "v9.9.9", repo, strict=True, ref=None)
    assert (repo / "old.txt").read_text() == "old\n"
    assert (repo / "wbspy" / "_version.py").read_text().strip().endswith('"0.0.1"')


def test_swap_recovery_missing_git(tmp_path):
    """死在 .git 归位前：repo 有新文件但没 .git，备份里有 → 自愈归位。"""
    repo = _fake_repo(tmp_path)
    backup = tmp_path / "wbspy.update-backup"
    # 模拟：repo 已被新内容替换但 .git 还没归位
    import shutil as _sh
    _sh.rmtree(repo / ".git")
    backup.mkdir()
    (backup / ".git").mkdir()
    (backup / ".git" / "HEAD").write_text("ref: x\n")
    update._swap_recovery(repo)
    assert (repo / ".git" / "HEAD").exists()
    assert not backup.exists()


def test_swap_recovery_rollback(tmp_path):
    """死在第一次 rename 后：repo 没了、备份在 → 整体回滚。"""
    repo = _fake_repo(tmp_path)
    backup = tmp_path / "wbspy.update-backup"
    repo.rename(backup)
    update._swap_recovery(repo)
    assert repo.is_dir() and (repo / ".git").exists()
