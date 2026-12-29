"""The pages in a real browser (Chromium without a window), against a panel with the real Xray."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import PASSWORD, ROOT
from ixr import totp, vmess
from lab import free_port, until
from playwright.sync_api import expect, sync_playwright

CHROMIUM = shutil.which("chromium-headless-shell") or shutil.which("chromium")
PROBE = 23500 + 50 * int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])
SECONDS = 1000  # Playwright counts in milliseconds
UID = "44444444-4444-4444-8444-444444444444"
MENU = {
    "总览": "dashboard", "流量统计": "usage", "出口节点": "outlets", "端口与分流": "ports", "自动选路": "pools",
    "DNS 解析": "dns",
    "用户管理": "users", "使用教程": "tutorials", "系统设置": "settings", "消息通知": "notify", "数据备份": "backups",
    "配置历史": "versions", "操作日志": "audit",
}
expect.set_options(timeout=10 * SECONDS)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    d, port = tmp_path_factory.mktemp("site"), free_port()
    with (d / "panel.log").open("w") as log:
        p = subprocess.Popen([sys.executable, ROOT / "tests/demo_panel.py", d, str(port), str(PROBE)], stdout=log, stderr=log)

    def answers():
        assert p.poll() is None, (d / "panel.log").read_text()[-2000:]
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2).status == 200
        except OSError:
            return False
    try:
        until(answers, 60)
        until(lambda: (d / "relay.log").exists(), 60)  # Xray has been started with the first configuration
        yield {"url": f"http://127.0.0.1:{port}", "spare": json.loads((d / "spare.json").read_text())}
    finally:
        p.terminate()
        p.wait(20)


@pytest.fixture(scope="module")
def browser():
    assert CHROMIUM, "needs Chromium, see README"
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROMIUM)
        yield b
        b.close()


@pytest.fixture
def visit(browser, site):
    """Opens a page in a browser of its own. Whatever the browser complains about fails the test."""
    opened, complaints = [], []

    def make(path, width=1280, height=900, **kw):
        c = browser.new_context(base_url=site["url"], viewport={"width": width, "height": height}, locale="zh-CN", **kw)
        opened.append(c)
        page = c.new_page()
        page.on("pageerror", lambda e: complaints.append(str(e)))
        page.on("console", lambda m: complaints.append(m.text) if m.type in ("error", "warning") else None)
        page.goto(path)
        return page
    yield make
    for c in opened:
        c.close()
    # The browser also reports every refused request (4xx); those the tests cause on purpose.
    assert [x for x in complaints if "the server responded with a status of 4" not in x] == []


def sign_in(page, name="boss", password=PASSWORD):
    page.get_by_label("用户名").fill(name)
    page.get_by_label("密码", exact=True).fill(password)
    page.get_by_role("button", name="登录", exact=True).click()


@pytest.fixture
def admin(visit):
    page = visit("/admin")
    sign_in(page)
    expect(page.get_by_role("button", name="退出登录")).to_be_visible()
    return page


def open_menu(page):
    """On a phone it is folded away."""
    if (fold := page.get_by_role("button", name="菜单")).is_visible():
        fold.click()


def go(page, name):
    open_menu(page)
    page.get_by_role("navigation", name="主菜单").get_by_role("link", name=name, exact=True).click()


def said(page, text):
    expect(page.locator(".toast")).to_contain_text(text, timeout=40 * SECONDS)


def apply_now(page):
    page.get_by_role("dialog", name="需要重启 Xray").get_by_role("button", name="立即应用").click()
    said(page, "Xray 已重启生效")


def fills(page):
    """The administrator's pages use the whole width, however wide the screen is."""
    right = page.evaluate("document.querySelector('.main').getBoundingClientRect().right")
    assert right == page.evaluate("document.documentElement.clientWidth")


def fits(page):
    """Nothing sticks out to the right."""
    assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0


def test_sign_in_and_every_page(visit):
    page = visit("/admin")
    sign_in(page, password="wrong-password")
    expect(page.get_by_role("alert")).to_contain_text("用户名或密码不正确")
    sign_in(page)
    expect(page.locator(".side")).to_contain_text("boss")
    for size in (1920, 1280, 390):
        page.set_viewport_size({"width": size, "height": 900})
        for name, route in MENU.items():
            go(page, name)
            expect(page).to_have_url(re.compile(f"#/{route}$"))
            expect(page.locator(".main h1")).to_have_text(name)
            expect(page.locator(".side a.active")).to_have_text(name)
            assert page.locator(".side").is_visible() == (size != 390)
            page.wait_for_load_state("networkidle")
            fits(page)
            fills(page)
            expect(page.locator(".main .problem, .main .err")).to_have_count(0)
    open_menu(page)
    page.get_by_role("link", name="账号安全").click()
    expect(page.get_by_role("heading", name="两步验证")).to_be_visible()
    open_menu(page)
    page.get_by_role("button", name="退出登录").click()
    expect(page.get_by_role("heading", name="登录后台")).to_be_visible()


def test_from_node_to_user(admin, visit, site):
    page, spare = admin, site["spare"]
    link = vmess.node_link("新加坡 04", spare["address"], spare["port"], {
        "id": spare["id"], "security": "auto", "network": "tcp", "header_type": "none", "host": "", "path": "", "tls": False,
        "sni": "", "alpn": [], "fingerprint": "", "cert_sha256": ""})
    # A node from a link, together with its line.
    go(page, "出口节点")
    page.get_by_label("vmess 链接", exact=True).fill(link)
    page.get_by_role("button", name="添加", exact=True).click()
    form = page.get_by_role("dialog", name="新增出口")
    expect(form.get_by_label("出口名称")).to_have_value("新加坡 04")
    form.get_by_role("button", name="保存").click()
    apply_now(page)
    row = page.get_by_role("row").filter(has=page.get_by_role("button", name="新加坡 04"))
    expect(row).to_contain_text("已开通")
    # What users call it, and where it stands.
    lines = page.locator(".line-row")
    expect(lines).to_have_count(4)
    page.get_by_label("新加坡 04 的线路名称").fill("狮城专线")
    lines.nth(3).get_by_role("button", name="保存名称").click()
    expect(lines.nth(3)).to_contain_text("狮城专线")
    page.get_by_role("button", name="上移 新加坡 04").click()
    expect(lines.nth(2)).to_contain_text("狮城专线")
    said(page, "已保存")
    # A port that does not look into the traffic.
    go(page, "端口与分流")
    page.get_by_role("link", name="新增端口").click()
    expect(page.locator(".main h1")).to_have_text("新增端口")
    page.get_by_label("监听端口").fill(str(spare["free"]))
    page.get_by_label("导出别名").fill("备用口")
    page.get_by_label("流量嗅探").uncheck()
    expect(page.get_by_label("只用于选路")).to_have_count(0)
    page.get_by_role("button", name="新增端口").click()
    apply_now(page)
    expect(page).to_have_url(re.compile(r"#/ports/\d+$"))
    expect(page.get_by_label("流量嗅探")).not_to_be_checked()
    # Somebody who may use both.
    go(page, "用户管理")
    page.get_by_label("用户名", exact=True).fill("carol")
    page.get_by_label("初始密码").fill(PASSWORD)
    page.locator("label.port", has_text="备用口").click()
    page.locator("label.port", has_text="狮城专线").click()
    page.get_by_role("button", name="创建用户").click()
    said(page, "没有断开任何连接")
    page.get_by_role("row").filter(has_text="@carol").get_by_role("button", name="编辑").click()
    page.get_by_text("单个节点链接（2）").click()
    line = page.locator(".link-row.grant", has_text="狮城专线")
    line.get_by_role("button", name="更换 UUID").click()
    typed = page.get_by_label("狮城专线 的新 UUID")
    typed.fill("not-a-uuid")
    page.get_by_role("button", name="更换", exact=True).click()
    said(page, "UUID")
    typed.fill(UID)
    page.get_by_role("button", name="更换", exact=True).click()
    expect(typed).to_have_count(0)
    portal = visit("/")
    sign_in(portal, "carol")
    expect(portal.locator(".nodes h3")).to_have_text(["carol | IXR | 备用口", "carol | IX | 狮城专线"])
    expect(portal.locator(".nodes")).to_contain_text(UID)
    # Deleting the node says what else that does.
    go(page, "出口节点")
    row.get_by_role("button", name="删除").click()
    question = page.get_by_role("dialog", name="请确认")
    expect(question).to_contain_text("解除 1 条授权")
    expect(question).to_contain_text("自动池")
    question.get_by_role("button", name="取消").click()
    expect(row).to_have_count(1)
    row.get_by_role("button", name="删除").click()
    question.get_by_role("button", name="继续").click()
    apply_now(page)
    expect(row).to_have_count(0)
    portal.reload()
    expect(portal.locator(".nodes h3")).to_have_text(["carol | IXR | 备用口"])


def test_old_credentials(admin):
    page = admin
    go(page, "用户管理")
    row = page.get_by_role("row").filter(has_text="@old-credentials")
    expect(page.get_by_role("row").filter(has_text="@alice")).to_have_count(1)
    expect(row).to_have_count(0)
    page.get_by_role("button", name="显示旧系统凭证（1）").click()
    row.get_by_role("button", name="编辑").click()
    expect(page.get_by_text("单个节点链接（1）")).to_be_visible()
    expect(page.get_by_role("button", name="重置订阅链接")).to_have_count(0)
    page.get_by_label("启用用户").last.uncheck()
    page.get_by_role("button", name="保存用户设置").click()
    said(page, "没有断开任何连接")
    expect(row.locator(".status")).to_have_text("已停用")


def test_rules_and_pools(admin):
    page = admin
    go(page, "自动选路")
    new = page.locator(".pool-grid .card").last
    new.get_by_label("池名称").fill("亚洲")
    new.get_by_label("自动包含关键词").fill("香港")
    expect(new.locator(".port.owned")).to_have_count(1)
    new.get_by_role("button", name="添加自动池").click()
    apply_now(page)
    go(page, "端口与分流")
    rule = page.locator(".card", has=page.get_by_role("heading", name="新增规则"))
    rule.get_by_label("规则名称").fill("聊天")
    rule.get_by_label("出口", exact=True).select_option(label="亚洲（自动选路）")
    rule.get_by_label("域名匹配").fill("domain:chat.example.com")
    rule.get_by_role("button", name="添加规则并应用").click()
    apply_now(page)
    saved = page.locator(".card.rule")
    expect(saved).to_have_count(1)
    expect(saved.get_by_label("域名匹配")).to_have_value("domain:chat.example.com")
    # A rule that Xray does not accept is not saved, and what was typed is still there.
    saved.get_by_label("域名匹配").fill("geosite:no-such-list")
    saved.get_by_role("button", name="保存规则").click()
    page.get_by_role("dialog", name="需要重启 Xray").get_by_role("button", name="立即应用").click()
    expect(saved.get_by_role("alert")).to_be_visible(timeout=40 * SECONDS)
    page.reload()
    expect(saved.get_by_label("域名匹配")).to_have_value("domain:chat.example.com")


def test_settings_records_and_two_step(admin, visit):
    page = admin
    go(page, "系统设置")
    server = page.locator(".card", has=page.get_by_role("heading", name="服务器启动配置（只读）"))
    expect(server).to_contain_text("ixr-xray.service")
    expect(server.locator("input, button")).to_have_count(0)
    page.get_by_role("link", name="账号安全").click()
    page.get_by_role("button", name="启用两步验证").click()
    card = page.locator(".card", has=page.get_by_role("heading", name="两步验证"))
    card.get_by_label("当前密码").fill(PASSWORD)
    card.get_by_role("button", name="继续").click()
    expect(page.get_by_role("img", name="两步验证二维码")).to_be_visible()
    secret = page.get_by_label("密钥", exact=True).input_value()
    page.get_by_label("输入验证器显示的 6 位数字").fill(totp.code_at(base64.b32decode(secret), int(time.time()) // totp.STEP))
    page.get_by_role("button", name="确认").click()
    codes = page.locator(".codes li")
    expect(codes).to_have_count(10)
    first, second = codes.nth(0).inner_text(), codes.nth(1).inner_text()
    try:
        other = visit("/admin")
        sign_in(other)
        other.get_by_label("验证码").fill(first)
        other.get_by_role("button", name="登录", exact=True).click()
        expect(other.locator(".side")).to_be_visible()
    finally:
        page.get_by_role("button", name="我已保存").click()
        page.get_by_role("button", name="停用").click()
        card.get_by_label("当前密码").fill(PASSWORD)
        card.get_by_label("验证码或恢复码").fill(second)
        card.get_by_role("button", name="停用").click()
        expect(page.get_by_role("button", name="启用两步验证")).to_be_visible()
    go(page, "操作日志")
    expect(page.locator(".main")).to_contain_text("两步验证")


def test_charts_and_availability(admin, visit):
    page = admin
    # The first page: the last 24 hours, and who used most today.
    expect(page.get_by_role("img", name=re.compile("流量图")).locator("path.down")).to_have_count(24)
    expect(page.locator(".ranking li")).to_have_count(2)
    go(page, "流量统计")
    chart = page.get_by_role("img", name=re.compile("流量图"))
    expect(chart).to_be_visible()
    expect(page.locator(".ranking li")).to_have_count(2)
    for name, columns in (("24 小时", 24), ("7 天", 7), ("30 天", 30)):
        page.get_by_role("button", name=name, exact=True).click()
        expect(chart.locator("path.down")).to_have_count(columns)
        expect(chart.locator("path.up")).to_have_count(columns)
    box = chart.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 80)
    expect(page.locator(".chart-tip")).to_contain_text("合计")
    today = time.strftime("%m-%d", time.gmtime(time.time() + 8 * 3600))
    expect(chart.locator("text").filter(has_text=re.compile(r"^\d\d-\d\d$")).first).to_be_visible()
    page.get_by_text("用表格查看").click()
    expect(page.locator(".chart-table tbody tr").last).to_contain_text(today)
    page.get_by_role("button", name="自定义", exact=True).click()
    page.get_by_role("button", name="查看", exact=True).click()
    expect(chart.locator("path.down")).to_have_count(14)
    page.get_by_label("对象", exact=True).select_option(label="alice（alice）")
    expect(page.locator(".ranking li")).to_have_count(4)
    page.get_by_label("统计", exact=True).select_option(label="出口节点")
    expect(page.locator(".ranking")).not_to_contain_text("IX ·")
    assert page.locator(".ranking li").count() >= 3  # the deleted node of another test may be there: probes are traffic, too
    expect(page.locator(".chart-table tbody tr")).to_have_count(14)

    go(page, "出口节点")
    page.get_by_role("button", name="香港 01 的可用性记录").click()
    dialog = page.get_by_role("dialog", name="可用性记录：香港 01")
    dialog.get_by_role("button", name="现在测试").click()
    expect(dialog.locator("tbody .status-badge.ok").first).to_be_visible(timeout=40 * SECONDS)
    expect(dialog.locator(".metric").first).to_contain_text("100.0%")
    dialog.get_by_role("button", name="关闭").last.click()
    go(page, "总览")  # each node hour by hour
    hours = page.get_by_role("img", name="香港 01 最近 24 小时的可用情况").locator("i")
    expect(hours).to_have_count(24)
    expect(hours.last).to_have_class("ok")

    phone = visit("/", 375, 812, has_touch=True, is_mobile=True, device_scale_factor=2)
    sign_in(phone, "bobby")
    expect(phone.get_by_role("img", name=re.compile("流量图")).locator("path.down")).to_have_count(7)
    expect(phone.locator(".ranking li")).to_have_count(4)
    expect(phone.get_by_label("Clash 订阅链接")).to_have_value(re.compile("format=clash$"))
    expect(phone.get_by_label("sing-box 订阅链接")).to_have_value(re.compile("format=sing-box$"))
    fits(phone)


def test_telegram_and_rules(admin):
    page, got = admin, []

    class Telegram(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *_):
            pass
    server = HTTPServer(("127.0.0.1", 0), Telegram)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        go(page, "消息通知")
        page.get_by_label("Telegram 接口地址").fill(f"http://127.0.0.1:{server.server_address[1]}")
        page.get_by_label("接收会话").fill("4242")
        page.get_by_label("用户快到期").uncheck()
        page.get_by_role("button", name="保存", exact=True).click()
        said(page, "已保存")
        page.get_by_label("机器人令牌").fill("123456789:" + "x" * 31 + "wxyz")
        page.get_by_role("button", name="保存令牌").click()
        expect(page.locator(".main")).to_contain_text("••••••wxyz")
        expect(page.get_by_label("机器人令牌")).to_have_value("")
        page.get_by_role("button", name="发送测试消息").click()
        said(page, "测试消息已发出")
        assert got[0]["chat_id"] == "4242" and "测试消息" in got[0]["text"]
        page.reload()
        expect(page.get_by_label("用户快到期")).not_to_be_checked()
        page.get_by_role("button", name="移除机器人").click()
        page.get_by_role("dialog", name="移除机器人").get_by_role("button", name="移除").click()
        expect(page.get_by_role("button", name="发送测试消息")).to_have_count(0)
    finally:
        server.shutdown()
        server.server_close()
    go(page, "系统设置")
    rules = page.get_by_label("Clash 和 sing-box 的规则")
    before = rules.input_value()
    page.get_by_role("button", name="保存设置").click()
    expect(page.get_by_role("alert")).to_contain_text("没有需要保存的修改")
    rules.fill(before + "\nDOMAIN,late.example.com,DIRECT")
    page.get_by_role("button", name="保存设置").click()
    expect(page.get_by_role("alert")).to_contain_text("最后一行必须是 MATCH")
    rules.fill("DOMAIN,first.example.com,DIRECT\n" + before)
    page.get_by_role("button", name="保存设置").click()
    said(page, "已保存")
    expect(rules).to_have_value("DOMAIN,first.example.com,DIRECT\n" + before)


def test_tutorial_on_a_phone(admin, visit):
    page = admin
    go(page, "使用教程")
    page.get_by_label("标题").fill("示例客户端")
    page.get_by_label("适用平台").fill("iOS")
    page.get_by_role("button", name="创建并开始编写").click()
    card = page.locator(".card.rule", has=page.get_by_role("heading", name="示例客户端 iOS"))
    card.get_by_label("正文").fill("先安装客户端。\n\n1. **导入**：粘贴订阅链接")
    card.get_by_label("启用（用户能看到）").check()
    card.get_by_role("button", name="保存", exact=True).click()
    said(page, "用户现在就能看到")

    phone = visit("/", 375, 812, has_touch=True, is_mobile=True, device_scale_factor=2)
    fits(phone)
    sign_in(phone, "alice")
    expect(phone.get_by_role("heading", name="alice", exact=True)).to_be_visible()
    fits(phone)
    expect(phone.locator(".status").first).to_have_text("正常")
    expect(phone.get_by_label("VMess 订阅链接")).to_have_value(re.compile(r"^https://panel\.example\.com/subscription\.php\?token="))
    assert phone.locator(".nodes article").count() >= 3
    tabs = phone.get_by_role("tab")
    for i in range(tabs.count()):
        tabs.nth(i).click()
        fits(phone)
    expect(phone.locator(".tutorial-steps")).to_contain_text("粘贴订阅链接")
    # Everything that can be tapped is on the screen and large enough to hit.
    for b in phone.get_by_role("button").all():
        box = b.bounding_box()
        assert box is None or (box["height"] >= 28 and box["x"] >= 0 and box["x"] + box["width"] <= 375), b.inner_text()
    tabs.first.click()
    if (picture := phone.locator(".tutorial-panel .picture")).count():
        picture.first.click()
        expect(phone.get_by_role("dialog")).to_be_visible()
        phone.get_by_role("button", name="关闭").click()
        expect(phone.get_by_role("dialog")).to_have_count(0)
    phone.get_by_label("显示名称").fill("爱丽丝")
    phone.get_by_label("当前密码").fill(PASSWORD)
    phone.get_by_role("button", name="保存账户设置").click()
    expect(phone.get_by_role("heading", name="爱丽丝")).to_be_visible()
    phone.get_by_role("button", name="退出登录").click()
    expect(phone.get_by_role("heading", name="线路服务中心")).to_be_visible()

    card.get_by_role("button", name="删除", exact=True).click()
    page.get_by_role("dialog", name="删除教程").get_by_role("button", name="删除").click()
    said(page, "教程已删除")
