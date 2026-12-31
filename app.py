#!/usr/bin/env python3
"""Bot-hosting 自动续期 — Camoufox + 住宅落地代理（代理失败 WARP 兜底）。

登录 bot-hosting.net（Turnstile），在账单页点 Renew free plan 续期；
冷却中则跳过。TG 纯文字通知，失败退出码非零报红。
"""

import logging
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from camoufox import DefaultAddons
from camoufox.sync_api import Camoufox


# setup_proxy.py 导出 PROXY_SERVER（本地 mihomo 住宅落地代理）；为空表示走 WARP 兜底
PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip()
REQUEST_PROXIES = (
    {"http": PROXY_SERVER, "https": PROXY_SERVER} if PROXY_SERVER else None
)


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("bothosting_renew")


def mask_email(email: str) -> str:
    if "@" not in email:
        return email[:1] + "***"
    local, domain = email.split("@", 1)
    ml = local[:1] + "***" if local else "***"
    md = f"{domain[0]}***.{domain.split('.')[-1]}" if "." in domain else domain[:1] + "***"
    return f"{ml}@{md}"


def mask_server_id(identifier: str) -> str:
    if not identifier or len(identifier) <= 4:
        return "***"
    return identifier[:2] + "***" + identifier[-2:]


def log(msg: str, level: str = "INFO"):
    logger.info(f"{ {'INFO': '[INFO]', 'WARN': '[WARN]', 'ERROR': '[ERROR]'}.get(level, '[INFO]') } {msg}")


def send_tg_message(token: str, chat_id: str, text: str):
    if not token or not chat_id:
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat_id, "text": text}, timeout=30)
        r.raise_for_status()
        log("Telegram 通知发送成功")
    except Exception as e:
        log(f"Telegram 通知异常: {e}", "ERROR")


def now_cst() -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")


def tg_caption(title: str, status: str, lines) -> str:
    body = "\n".join(lines)
    return f"🖥️ {title} 续期通知\n\n{status}\n{body}\n⏱️ 续期时间: {now_cst()}"


def restart_warp():
    log("正在重启 WARP 以更换 IP...")
    try:
        old_ip = requests.get("https://api.ipify.org", timeout=10).text
        log(f"当前 IP: {mask_ip(old_ip)}")
    except Exception:
        pass
    try:
        subprocess.run(["sudo", "warp-cli", "--accept-tos", "disconnect"], check=False, timeout=30, capture_output=True)
        time.sleep(3)
        try:
            subprocess.run(["sudo", "warp-cli", "--accept-tos", "registration", "delete"], check=True, timeout=30, capture_output=True)
        except subprocess.CalledProcessError:
            pass
        subprocess.run(["sudo", "warp-cli", "--accept-tos", "registration", "new"], check=True, timeout=30, capture_output=True)
        time.sleep(3)
        subprocess.run(["sudo", "warp-cli", "--accept-tos", "connect"], check=True, timeout=30, capture_output=True)
        time.sleep(10)
        new_ip = requests.get("https://api.ipify.org", timeout=10).text
        log(f"WARP 重连成功，新 IP: {mask_ip(new_ip)}")
        return True
    except Exception as e:
        log(f"WARP 重连失败: {e}", "ERROR")
        return False


def mask_ip(ip: str) -> str:
    return re.sub(r"(\d+\.\d+)\..*", r"\1.*.*", ip.strip())


_ROTATE_INDEX = 0


def _controller_json(method, path, body=None):
    resp = requests.request(
        method, f"http://127.0.0.1:9090{path}", json=body, timeout=15
    )
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def rotate_proxy():
    """换落地 IP：把落地选择切到另一个住宅节点。

    只触发 url-test 重新测速通常还是选回最快那个节点，出口 IP 不变，
    Turnstile 在同一 IP 上会一直失败；必须真正切换落地节点。
    """
    if not PROXY_SERVER:
        return restart_warp()
    log("正在轮换代理出口（换落地节点）...")
    try:
        old_ip = requests.get(
            "https://api.ipify.org", proxies=REQUEST_PROXIES, timeout=15
        ).text.strip()
        log(f"当前出口 IP: {mask_ip(old_ip)}")
    except Exception:
        old_ip = ""
    try:
        from urllib.parse import quote

        auto = _controller_json("GET", f"/proxies/{quote('🏠 住宅自动')}")
        landing = _controller_json("GET", f"/proxies/{quote('🏠 落地选择')}")
        nodes = auto.get("all") or []
        if len(nodes) < 2:
            raise RuntimeError("住宅节点不足 2 个，无法换落地")
        current = landing.get("now")
        if current == "🏠 住宅自动":
            current = auto.get("now")
        global _ROTATE_INDEX
        chosen = current
        for _ in range(len(nodes)):
            _ROTATE_INDEX = (_ROTATE_INDEX + 1) % len(nodes)
            if nodes[_ROTATE_INDEX] != current:
                chosen = nodes[_ROTATE_INDEX]
                break
        _controller_json(
            "PUT", f"/proxies/{quote('🏠 落地选择')}", {"name": chosen}
        )
        log("落地节点已切换到另一个住宅节点")
    except Exception as e:
        log(f"切换落地节点失败，退回重新测速: {e}", "WARN")
        for group in ("⚡ 自动选择", "🏠 住宅自动"):
            try:
                requests.get(
                    f"http://127.0.0.1:9090/group/{group}/delay",
                    params={
                        "url": "http://www.gstatic.com/generate_204",
                        "timeout": 5000,
                    },
                    timeout=30,
                )
            except Exception:
                pass
    # 等新落地生效，确认出口 IP 已变化（OpenVPN 节点首次拨号需要时间）
    for _ in range(10):
        time.sleep(3)
        try:
            new_ip = requests.get(
                "https://api.ipify.org", proxies=REQUEST_PROXIES, timeout=15
            ).text.strip()
        except Exception:
            continue
        if new_ip and new_ip != old_ip:
            log(f"代理轮换完成，新出口 IP: {mask_ip(new_ip)}")
            return True
    log("代理轮换后出口 IP 未确认变化，继续尝试", "WARN")
    return True


def safe_goto(page, url, timeout=45000):
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    except Exception as e:
        log(f"goto 超时/异常: {str(e)[:100]}")



CHECK_TS_SOLVED_JS = """() => {
    for (const inp of document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]')) {
        if (inp.value && inp.value.length > 20) return true;
    }
    if (window.__wbTok && window.__wbTok.length > 20) return true;
    const iframe = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
    if (iframe && iframe.getAttribute("data-state") === "solved") return true;
    const success = document.getElementById('success');
    return !!(success && getComputedStyle(success).display !== 'none');
}"""

WB_BOX_JS = """() => {
    const wb = document.getElementById('wb-ts-widget');
    if (wb) {
        const r = wb.getBoundingClientRect();
        if (r.width >= 150 && r.height >= 30) return { x: r.x, y: r.y, w: r.width, h: r.height };
    }
    const els = [...document.querySelectorAll('.cf-turnstile, iframe')];
    for (const el of els) {
        const r = el.getBoundingClientRect();
        if (r.width >= 180 && r.width <= 460 && r.height >= 30 && r.height <= 130) {
            if (el.tagName === 'IFRAME' || String(el.className).includes('cf-turnstile')) {
                return { x: r.x, y: r.y, w: r.width, h: r.height };
            }
        }
    }
    return null;
}"""


def try_click_ts_frame(page) -> bool:
    """在 Turnstile iframe 内直接点击复选框（若 DOM 可访问）；否则返回 False 走坐标点击。"""
    for f in page.frames:
        if "challenges.cloudflare.com" not in (f.url or ""):
            continue
        for sel in ('input[type="checkbox"]', '[role="checkbox"]', 'label'):
            try:
                loc = f.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=3000)
                    return True
            except Exception:
                continue
    return False


def solve_turnstile(page, timeout_s=75, tag="Turnstile") -> bool:
    log(f"等待 {tag} 验证...")
    start = time.time()
    attempt = 0
    first_seen = None
    while time.time() - start < timeout_s:
        try:
            if page.evaluate(CHECK_TS_SOLVED_JS):
                log(f"✅ {tag} 验证成功")
                return True
            boxes = []
            try:
                for f in page.frames:
                    if "challenges.cloudflare.com" in (f.url or ""):
                        try:
                            el = f.frame_element()
                            b = el.bounding_box() if el else None
                            if b and b["width"] >= 100 and b["height"] >= 20:
                                boxes.append({"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]})
                        except Exception:
                            pass
            except Exception:
                pass
            if not boxes:
                b0 = page.evaluate(WB_BOX_JS)
                if b0:
                    boxes.append(b0)
            if boxes:
                if first_seen is None:
                    first_seen = time.time()
                    time.sleep(2)  # 等组件进入可交互状态再点
                if time.time() - first_seen < 3:
                    time.sleep(0.5)
                    continue
                box = boxes[attempt % len(boxes)]
                if attempt % 3 == 0 and try_click_ts_frame(page):
                    log(f"iframe 内点击 {tag} 复选框")
                else:
                    offset = 27 if attempt % 3 != 2 else min(90, box["w"] * 0.3)
                    x, y = box["x"] + offset, box["y"] + box["h"] / 2
                    try:
                        page.mouse.move(x - 45, y + 22, steps=8)
                        time.sleep(0.12)
                        page.mouse.move(x, y, steps=6)
                        page.mouse.click(x, y)
                        log(f"尝试点击 {tag} ({int(x)},{int(y)}) 第 {attempt + 1} 次")
                    except Exception:
                        pass
                attempt += 1
                for _ in range(8):
                    time.sleep(1)
                    if page.evaluate(CHECK_TS_SOLVED_JS):
                        log(f"✅ {tag} 验证成功")
                        return True
            else:
                time.sleep(1.5)
        except Exception as e:
            log(f"{tag} 检查异常: {e}", "WARN")
            time.sleep(1.5)
    log(f"⏰ {tag} 验证超时", "WARN")
    return False


# ====================== 启动验证码 API ======================

BASE_URL = "https://bot-hosting.net"
EMAIL = os.environ.get("EMAIL", "").strip()
PASSWORD = os.environ.get("PASSWORD", "").strip()
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TG_CHAT_ID", "").strip()

DATE_RE = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})"


def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(":")
        h, m = int(h), int(m)
        return f"{h}h{m}min" if h > 0 else f"{m}min"
    except Exception:
        return countdown_str


def normalize_date(date_str: str) -> str:
    parts = date_str.split("/")
    if len(parts) == 3:
        if len(parts[2]) == 4:
            return f"{parts[2]}/{int(parts[0]):02d}/{int(parts[1]):02d}"
        if len(parts[0]) == 4:
            return f"{parts[0]}/{int(parts[1]):02d}/{int(parts[2]):02d}"
    return date_str


def extract_expiry(text: str):
    for pattern in (r"[Ee]xpires\s*[:\-]?\s*" + DATE_RE, DATE_RE):
        match = re.search(pattern, text)
        if match:
            return normalize_date(match.group(1))
    return None


def page_text(page) -> str:
    try:
        return page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def expiry_from_page(page):
    try:
        metas = page.evaluate(
            "() => Array.from(document.querySelectorAll('.st-meta')).map(e => e.innerText).join('\\n')")
        found = extract_expiry(metas or "")
        if found:
            return found
    except Exception:
        pass
    return extract_expiry(page_text(page))


def notify(status: str, extra: str = "", error: str = "", expiry: str = ""):
    lines = [f"👤 登录账户: {mask_email(EMAIL)}"]
    if expiry:
        lines.append(f"📅 到期时间: {expiry}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    send_tg_message(TG_TOKEN, TG_CHAT,
                    tg_caption("Bot-hosting", status, lines).replace("🖥️ ", "🇫🇮 ", 1))


def login(page) -> bool:
    log(f"访问 {BASE_URL}/login")
    safe_goto(page, f"{BASE_URL}/login")
    time.sleep(3)
    # Continue with email
    try:
        page.click('button[type="submit"]', timeout=15000)
    except Exception as e:
        log(f"点击 Continue with email 失败: {e}", "WARN")
    try:
        page.wait_for_selector('input[type="email"]', timeout=30000)
    except Exception:
        log("邮箱输入框未出现", "ERROR")
        return False
    page.fill('input[type="email"]', EMAIL)
    time.sleep(1)
    page.fill('input[type="password"]', PASSWORD)
    time.sleep(2)
    if not solve_turnstile(page, timeout_s=90, tag="登录 Turnstile"):
        log("登录 Turnstile 未通过，仍尝试提交", "WARN")
    page.click('button[type="submit"]')
    log("已提交登录")
    time.sleep(6)
    safe_goto(page, f"{BASE_URL}/dash/billings")
    time.sleep(3)
    url = page.url
    log(f"当前URL: {url}")
    return "/dash/billings" in url and "/login" not in url and "error=" not in url


def renew_once(page):
    """Return (ok, status, extra, expiry)."""
    if not login(page):
        return False, "❌ 登录失败", "", ""
    log("✅ 登录成功，已到达账单页")
    time.sleep(3)
    current_expiry = expiry_from_page(page)
    if current_expiry:
        log(f"📅 当前到期日期: {current_expiry}")

    text = page_text(page)
    countdown = re.search(r"(?:Renew in|Renewal cooldown)\s+(\d{1,2}:\d{2}:\d{2})", text, re.I)
    renew_btn = page.locator('button:has-text("Renew free plan")')
    if countdown and renew_btn.count() == 0:
        friendly = format_countdown(countdown.group(1))
        log(f"⏳ 未到续期时间，倒计时: {countdown.group(1)}")
        return True, "⏳ 未到续期时间", f"⏱️ 可续期时间: {friendly}后", current_expiry or "（未获取到）"
    if renew_btn.count() == 0:
        log("未找到续期按钮或倒计时，状态未知", "WARN")
        return False, "ℹ️ 无需续期", "当前状态未知，请手动检查", current_expiry or "（未获取到）"

    log("点击续期按钮，等待验证窗口...")
    renew_btn.first.click()
    time.sleep(10)
    if not solve_turnstile(page, timeout_s=90, tag="续期 Turnstile"):
        return False, "❌ 续期失败", "", current_expiry or ""
    time.sleep(3)
    try:
        page.click('div[role="dialog"] button.btn-primary', timeout=15000)
        log("✅ 已点击弹窗续期按钮")
    except Exception as e:
        log(f"弹窗续期按钮点击失败: {e}", "WARN")
    time.sleep(5)
    safe_goto(page, f"{BASE_URL}/dash/billings")
    time.sleep(5)
    new_text = page_text(page)
    new_expiry = expiry_from_page(page)
    new_countdown = re.search(r"(?:Renewal cooldown|Renew in)\s+(\d{1,2}:\d{2}:\d{2})", new_text)
    if new_countdown:
        friendly = format_countdown(new_countdown.group(1))
        log(f"✅ 续期成功，新的倒计时: {new_countdown.group(1)}")
        return True, "✅ 续期成功", f"⏱️ 可续期时间: {friendly}后", new_expiry or "（未获取到）"
    if new_expiry and new_expiry != current_expiry:
        log(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
        return True, "✅ 续期成功", "到期日期已更新", new_expiry
    log("续期结果未知，到期日期未变化", "WARN")
    return False, "⚠️ 续期可能未成功", "请登录后台检查", current_expiry or "（未获取到）"


def process_account() -> bool:
    for attempt in range(1, 4):
        if attempt > 1:
            log(f"第 {attempt}/3 次尝试（新会话 + 新 IP）...", "WARN")
            rotate_proxy()
            time.sleep(5)
        camou_kwargs = dict(headless=False, humanize=True, geoip=True, locale="en-US",
                            exclude_addons=[DefaultAddons.UBO], i_know_what_im_doing=True)
        if PROXY_SERVER:
            camou_kwargs["proxy"] = {"server": PROXY_SERVER}
        try:
            with Camoufox(**camou_kwargs) as browser:
                page = browser.new_page()
                ok, status, extra, expiry = renew_once(page)
                if ok or attempt == 3:
                    notify(status, extra=extra, expiry=expiry)
                    return ok
                log(f"本次未成功（{status}），换 IP 重试", "WARN")
        except Exception as e:
            log(f"处理异常: {e}", "ERROR")
            if attempt == 3:
                notify("❌ 续期失败", error=str(e)[:150])
    return False


def main():
    if not (EMAIL and PASSWORD):
        log("未配置 EMAIL 和 PASSWORD，脚本终止", "ERROR")
        sys.exit(1)
    ok = process_account()
    log(f"🏁 脚本执行完毕: {'成功' if ok else '失败'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
