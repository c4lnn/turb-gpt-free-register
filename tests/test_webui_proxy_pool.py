"""配置页真实浏览器回归；先构建 webui/frontend，需安装 Playwright 和 Chrome。"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://127.0.0.1:5100"


def serve_isolated(directory):
    sys.path.insert(0, str(ROOT))
    from config import env_loader

    # 子进程不复用生产配置、凭据或数据库；真实配置 API 写入临时文件。
    for key in env_loader.read_env_file():
        os.environ.pop(key, None)
    root = Path(directory)
    env_loader._ENV_PATH = root / ".env"
    env_loader._ENV_PATH.write_text(
        'PROXY_POOL="[]"\nRUNTIME_STORAGE_BACKEND="sqlite"\n'
        'REGISTER_EMAIL="old@example.test"\nREGISTER_NAME=""\nOTP_MAX_WAIT="0"\n'
        'ENABLE_HUMANIZE_DELAY="True"\nHUMANIZE_DELAY_FACTOR="1.5"\n'
        'EMAIL_SOURCE="generic_api"\nPLAN_CHECK_PROXY_MODE="auto"\nSMS_PROVIDER="l"\n'
        'SMS_API_KEY="synthetic-original"\nSMSBOWER_SERVICE="legacy"\nSMSBOWER_COUNTRY=""\n',
        encoding="utf-8",
    )
    import config
    config.reload_all()
    from core.infra import db
    from core.infra.sqlite_store import SQLiteRuntimeStore

    for name, value in list(vars(db).items()):
        if isinstance(value, Path) and value.is_relative_to(ROOT):
            setattr(db, name, root / value.relative_to(ROOT))
    db._SQLITE_PATH_BINDINGS = {
        name: root / path.relative_to(ROOT)
        for name, path in db._SQLITE_PATH_BINDINGS.items()
    }
    db._SQLITE_STORE = SQLiteRuntimeStore(db._RUNTIME_DB)
    db._SQLITE_STORE.initialize()
    from webui.app import create_app
    create_app(auth_code="proxy-pool-browser-test").run(
        host="127.0.0.1", port=5100, use_reloader=False
    )


class RegistrationCountryConfigTests(unittest.TestCase):
    def test_isolated_country_round_trip_and_missing_key_default(self):
        from config import env_loader
        from webui import config_editor
        with tempfile.TemporaryDirectory() as directory, patch.object(env_loader, "_ENV_PATH", Path(directory) / ".env"), patch.dict(os.environ, {}, clear=True):
            env_loader.env_path().write_text("", encoding="utf-8")
            field = next(item for item in config_editor.get_config() if item["key"] == "REGISTRATION_IP_COUNTRY")
            self.assertEqual(field["value"], "BR")
            self.assertEqual(field["options"], [
                {"value": "US", "label": "美国"}, {"value": "JP", "label": "日本"},
                {"value": "BR", "label": "巴西"}, {"value": "VN", "label": "越南"},
            ])
            for code in ("US", "JP", "BR", "VN"):
                config_editor.update_config({"REGISTRATION_IP_COUNTRY": code})
                actual = next(item for item in config_editor.get_config() if item["key"] == "REGISTRATION_IP_COUNTRY")
                self.assertEqual(actual["value"], code)
                self.assertEqual(env_loader.read_env_file()["REGISTRATION_IP_COUNTRY"], code)

    def test_invalid_country_rejects_entire_change_set(self):
        from config import env_loader
        from webui import config_editor
        with tempfile.TemporaryDirectory() as directory, patch.object(env_loader, "_ENV_PATH", Path(directory) / ".env"), patch.dict(os.environ, {}, clear=True):
            env_loader.env_path().write_text("", encoding="utf-8")
            config_editor.update_config({"REGISTRATION_IP_COUNTRY": "BR", "PROXY_POOL": []})
            before = env_loader.env_path().read_bytes()
            for value in ("", " ", "CN", "US,JP", ["US"], ["US", "JP"], None):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    config_editor.update_config({"PROXY_POOL": ["http://example.test:1234"], "REGISTRATION_IP_COUNTRY": value})
                self.assertEqual(env_loader.env_path().read_bytes(), before)
                self.assertEqual(os.environ["REGISTRATION_IP_COUNTRY"], "BR")
                self.assertEqual(os.environ["PROXY_POOL"], "[]")


class ProxyPoolBrowserTests(unittest.TestCase):
    def setUp(self):
        if sync_playwright is None:
            self.skipTest("需要 Playwright：pip install playwright")
        if not (ROOT / "webui/frontend/dist/index.html").exists():
            self.skipTest("需要先在 webui/frontend 执行 npm run build")
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="webui-config-test-"))
        self.env_path = Path(directory) / ".env"
        server = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", directory],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(server.wait, timeout=10)
        self.addCleanup(server.terminate)
        for _ in range(100):
            self.assertIsNone(server.poll(), "隔离测试服务器启动失败（5100 可能被占用）")
            try:
                with urlopen(f"{BASE_URL}/login", timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail("隔离测试服务器启动超时")
        playwright = self.enterContext(sync_playwright())
        browser = self.enterContext(playwright.chromium.launch(channel="chrome"))
        self.page = browser.new_page(viewport={"width": 1440, "height": 1000})
        self.page.goto(f"{BASE_URL}/login")
        self.page.locator('[name="auth_code"]').fill("proxy-pool-browser-test")
        self.page.locator('button[type="submit"]').click()
        self.page.get_by_role("button", name="配置", exact=True).click()
        self.save_button = self.page.locator("main > header").get_by_role("button", name=re.compile("^保存"))
        expect(self.save_button).to_have_text("保存")
        expect(self.page.get_by_label("显示名称", exact=True)).to_be_visible()

    def reload_config(self):
        with self.page.expect_response("**/api/config") as result:
            self.page.get_by_role("button", name="重新加载", exact=True).click()
        self.assertEqual(result.value.status, 200)
        expect(self.page.get_by_role("button", name="重新加载", exact=True)).to_be_enabled()
        return {item["key"]: item for item in result.value.json()}

    def save(self, *, status=200):
        with self.page.expect_response(
            lambda response: response.url.endswith("/api/config") and response.request.method == "POST"
        ) as result:
            self.save_button.click()
        self.assertEqual(result.value.status, status)
        if status == 200:
            expect(self.save_button).to_have_text(re.compile("^保存(修改)?$"))
            expect(self.save_button).to_be_disabled()
        return result.value.request.post_data_json["updates"]

    def test_continuous_input(self):
        page = self.page
        for label, kind, initial, replacement in [
            ("手动注册邮箱", "text", "old@example.test", "new"),
            ("显示名称", "text", "", "abc"),
            ("OTP 最长等待(秒)", "number", "0", "123"),
            ("停顿倍率", "number", "1.5", "2.5"),
        ]:
            with self.subTest(label=label):
                field = page.get_by_label(label, exact=True)
                expect(field).to_have_attribute("type", kind)
                expect(field).to_have_value(initial)
                field.press("ControlOrMeta+a")
                page.keyboard.press("Backspace")
                expect(field).to_have_value("")
                page.keyboard.type(replacement[0])
                expect(field).to_be_focused()
                page.keyboard.type(replacement[1:])
                expect(field).to_have_value(replacement)
                page.keyboard.press("Backspace")
                expect(field).to_be_focused()
                page.keyboard.type(replacement[-1])
                expect(field).to_have_value(replacement)
        name = page.get_by_label("显示名称", exact=True)
        name.select_text()
        page.keyboard.press("ControlOrMeta+c")
        page.keyboard.press("Backspace")
        page.keyboard.press("ControlOrMeta+v")
        expect(name).to_have_value("abc")
        expect(name).to_be_focused()

    def test_numeric_validation_and_typed_save(self):
        wait = self.page.get_by_label("OTP 最长等待(秒)", exact=True)
        factor = self.page.get_by_label("停顿倍率", exact=True)
        name = self.page.get_by_label("显示名称", exact=True)
        wait.fill("12.5")
        factor.fill("0.75")
        name.fill("  Example  ")
        before = self.env_path.read_bytes()
        self.save_button.click()
        expect(wait).to_have_attribute("aria-invalid", "true")
        expect(self.page.get_by_text("请输入整数。", exact=True)).to_be_visible()
        expect(wait).to_have_value("12.5")
        self.assertTrue(self.env_path.read_bytes() == before)
        wait.fill("12")
        updates = self.save()
        self.assertEqual(updates, {"OTP_MAX_WAIT": 12, "HUMANIZE_DELAY_FACTOR": 0.75, "REGISTER_NAME": "Example"})
        saved = self.reload_config()
        for key, value in updates.items():
            self.assertEqual(saved[key]["value"], value)
        for field, text in [(wait, "12"), (factor, "0.75"), (name, "Example")]:
            expect(field).to_have_value(text)
            field.press("End")
            self.page.keyboard.press("2")
            expect(field).to_have_value(text + "2")

    def test_secret_remains_masked(self):
        page = self.page
        page.get_by_role("tab", name="GrizzlySMS", exact=True).click()
        field = page.get_by_label("GrizzlySMS API密钥", exact=True)
        old = "synthetic-original"
        draft = "synthetic-replacement"

        def check_masked(value):
            self.assertEqual(field.get_attribute("type"), "password")
            self.assertTrue(field.input_value() == value)
            text = page.locator("body").inner_text()
            self.assertTrue(old not in text and draft not in text)

        check_masked("")
        self.assertIn("已配置", field.get_attribute("placeholder"))
        field.fill("discard")
        field.clear()
        name = page.get_by_label("显示名称", exact=True)
        name.fill("sample")
        self.assertTrue("SMS_API_KEY" not in self.save())
        self.assertTrue(old in self.env_path.read_text(encoding="utf-8"))
        name.select_text()
        page.keyboard.press("ControlOrMeta+c")
        field.click()
        page.keyboard.type(draft[0])
        check_masked(draft[0])
        page.keyboard.type(draft[1:])
        page.keyboard.press("ControlOrMeta+v")
        check_masked(draft + "sample")
        page.route("**/api/config", lambda route: route.fulfill(status=503, json={"error": "测试保存失败"}), times=1)
        self.save(status=503)
        expect(page.get_by_text("配置操作失败", exact=True)).to_be_visible()
        check_masked(draft + "sample")
        field.press("End")
        page.keyboard.press("Backspace")
        check_masked(draft + "sampl")
        self.save()
        check_masked("")
        self.assertTrue(draft + "sampl" in self.env_path.read_text(encoding="utf-8"))
        saved = self.reload_config()["SMS_API_KEY"]
        self.assertTrue(saved["configured"] and not saved["value"])
        check_masked("")

    def test_repair_country_and_save_special_controls(self):
        page = self.page
        with self.env_path.open("a", encoding="utf-8") as env:
            env.write('REGISTRATION_IP_COUNTRY="XX"\n')
        self.reload_config()
        country = page.get_by_role("combobox", name="注册 IP 国家", exact=True)
        expect(country).to_have_attribute("aria-invalid", "true")
        expect(page.get_by_text("请选择美国、日本、巴西或越南。", exact=True)).to_be_visible()
        countries = {"美国": "US", "日本": "JP", "巴西": "BR", "越南": "VN"}
        for label, code in countries.items():
            country.click()
            expect(page.get_by_role("option")).to_have_text(list(countries))
            page.get_by_role("option", name=label, exact=True).click()
            expect(country.locator('[data-slot="select-value"]')).to_have_text(label)
            self.assertEqual(self.save()["REGISTRATION_IP_COUNTRY"], code)
        switch = page.get_by_role("switch", name="启用随机停顿")
        switch.click()
        direct = page.get_by_role("button", name="强制直连", exact=True)
        provider = page.get_by_role("button", name="本地 H", exact=True)
        direct.click()
        provider.click()
        page.get_by_role("checkbox", name="Outlook 邮箱池", exact=True).click()
        page.get_by_role("button", name="上移 Outlook 邮箱池").click()
        self.assertEqual(self.save(), {
            "ENABLE_HUMANIZE_DELAY": False, "PLAN_CHECK_PROXY_MODE": "direct",
            "SMS_PROVIDER": "h", "EMAIL_SOURCE": "outlook,generic_api",
        })
        self.reload_config()
        expect(country.locator('[data-slot="select-value"]')).to_have_text("越南")
        expect(switch).not_to_be_checked()
        expect(direct).to_have_attribute("aria-pressed", "true")
        expect(provider).to_have_attribute("aria-pressed", "true")
        order = page.get_by_role("list", name="邮箱来源优先顺序")
        expect(order.get_by_role("listitem")).to_contain_text(["Outlook 邮箱池", "通用 API 邮箱"])

    def test_dynamic_select_refresh_and_search(self):
        page = self.page
        page.get_by_role("tab", name="SMSBower", exact=True).click()
        service = page.get_by_role("combobox", name="SMSBower服务代码", exact=True)
        country = page.get_by_role("combobox", name="SMSBower国家ID", exact=True)
        refresh = page.get_by_role("button", name="刷新选项")
        endpoint = "**/api/smsbower/metadata"
        services = [{"value": "next", "label": "新服务"}, {"value": "other", "label": "其他服务"}]
        countries = [{"id": 17, "name": "甲国"}, {"id": 25, "name": "乙国"}]
        replies = iter([
            {"services": [], "countries": []},
            {"services": services, "countries": countries},
            {"ok": False, "error": "模拟刷新失败"},
            {"services": [*services, {"value": "legacy", "label": "原服务"}], "countries": countries},
        ])
        page.route(endpoint, lambda route: route.fulfill(json=next(replies)))
        expect(service.locator('[data-slot="select-value"]')).to_have_text("当前值 (legacy)")
        expect(country).to_be_disabled()
        refresh.click()
        expect(page.get_by_text("已加载 0 个服务、0 个国家", exact=True)).to_be_visible()
        expect(country).to_be_disabled()
        refresh.click()
        expect(country).to_be_enabled()
        expect(service.locator('[data-slot="select-value"]')).to_have_text("当前值 (legacy)")
        refresh.click()
        expect(page.get_by_text("获取失败：模拟刷新失败", exact=True)).to_be_visible()
        expect(service.locator('[data-slot="select-value"]')).to_have_text("当前值 (legacy)")
        country.click()
        expect(page.get_by_role("option")).to_have_text(["甲国", "乙国"])
        page.keyboard.press("Escape")
        refresh.click()
        expect(service.locator('[data-slot="select-value"]')).to_have_text("原服务")
        page.get_by_label("搜索SMSBower服务代码", exact=True).fill("next")
        service.click()
        expect(page.get_by_role("option")).to_have_text(["新服务", "原服务"])
        page.get_by_role("option", name="新服务").click()
        page.get_by_label("搜索SMSBower国家ID", exact=True).fill("乙")
        country.click()
        expect(page.get_by_role("option")).to_have_text(["乙国"])
        page.get_by_role("option", name="乙国").click()
        expect(service.locator('[data-slot="select-value"]')).to_have_text("新服务")
        expect(country.locator('[data-slot="select-value"]')).to_have_text("乙国")
        self.assertEqual(self.save(), {"SMSBOWER_SERVICE": "next", "SMSBOWER_COUNTRY": "25"})
        self.reload_config()
        expect(service.locator('[data-slot="select-value"]')).to_have_text("当前值 (next)")
        expect(country.locator('[data-slot="select-value"]')).to_have_text("当前值 (25)")

    def test_edit_save_reload_and_clear(self):
        page = self.page
        page.get_by_role("navigation", name="配置分组").get_by_role(
            "button", name="代理池"
        ).click()
        field = page.get_by_label("代理池(每行一个)", exact=True)
        expect(field).to_have_value("")
        field.press("h")
        expect(field).to_have_value("h")
        field.press("t")
        expect(field).to_have_value("ht")
        proxies = ["http://127.0.0.1:18080", "socks5://127.0.0.1:18081"]
        field.fill(f"  {proxies[0]}  \n\n{proxies[1]}\n")
        self.save_button = page.locator('[id="config-代理池"]').get_by_role(
            "button", name="保存修改", exact=True
        )
        self.save()
        self.reload_config()
        expect(field).to_have_value("\n".join(proxies))
        field.press("End")
        field.press("x")
        expect(field).to_have_value("\n".join(proxies) + "x")
        field.press("Backspace")
        for width, height in [(1440, 1000), (390, 844)]:
            page.set_viewport_size({"width": width, "height": height})
            field.scroll_into_view_if_needed()
            expect(field).to_be_visible()
            expect(field).to_be_editable()
            if output := os.environ.get("WEBUI_TEST_SCREENSHOTS"):
                Path(output).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(output) / f"proxy-pool-{width}.png"))
        field.fill("")
        self.save()
        self.reload_config()
        expect(field).to_have_value("")
        values = page.request.get(f"{BASE_URL}/api/config").json()
        self.assertEqual(next(item["value"] for item in values if item["key"] == "PROXY_POOL"), [])
        self.assertIn('PROXY_POOL="[]"', self.env_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        serve_isolated(sys.argv[2])
    else:
        unittest.main()
