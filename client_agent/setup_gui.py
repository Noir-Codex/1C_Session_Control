from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Keep the dynamically selected Windows adapter inside frozen setup builds.
import client_agent.platform.windows as _windows_platform

from client_agent.communication.client import AgentApiClient, AgentApiError
from client_agent.ipc import request_service_sync
from client_agent.platform import current_platform
from client_agent.service_control import is_service_running, set_service_startup, set_tray_startup
from client_agent.storage.config import AgentConfig, load_json


PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark;font-family:"Segoe UI",sans-serif;background:#0d1117;color:#f0f6fc;--panel:#161b22;--border:#30363d;--muted:#8b949e;--accent:#2f81f7;--good:#3fb950;--warn:#d29922;--bad:#f85149}*{box-sizing:border-box}body{margin:0;padding:20px 24px 24px}h1{font-size:21px;margin:0 0 5px}p{margin:0 0 15px;color:var(--muted);font-size:13px}.group{border:1px solid var(--border);background:var(--panel);border-radius:8px;padding:14px 16px;margin-top:12px}.group h2{font-size:13px;margin:0 0 10px;color:#c9d1d9}.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}label{display:block;margin:9px 0 6px;color:#b1bac4;font-size:12px}input,textarea{width:100%;padding:9px 10px;border:1px solid #30363d;border-radius:6px;background:#0d1117;color:#f0f6fc;font:inherit;font-size:13px}input:focus,textarea:focus{outline:1px solid var(--accent);border-color:var(--accent)}textarea{min-height:70px;resize:vertical}.inline{display:flex;gap:7px}.inline button{white-space:nowrap}.check{display:flex;align-items:center;gap:8px;margin-top:11px}.check input{width:auto}.state{font-size:12px;color:var(--muted);margin:6px 0}.row{display:flex;align-items:center;gap:8px}.row>div{flex:1}.actions{display:flex;justify-content:flex-end;align-items:center;gap:8px;margin-top:16px}button{height:36px;padding:0 13px;border:1px solid var(--border);border-radius:6px;background:#21262d;color:#f0f6fc;font:inherit;font-size:13px;cursor:pointer}button.primary{background:var(--accent);border-color:var(--accent)}button:disabled{opacity:.6;cursor:wait}#message{min-height:20px;margin-top:10px;font-size:12px;color:#ff7b72}.success{color:#7ee787!important}.warning{color:#e3b341!important}@media(max-width:640px){body{padding:15px}.grid{grid-template-columns:1fr}.actions{flex-wrap:wrap}}
</style></head><body>
<h1>Настройки Client Agent</h1><p>Агент контролирует файловые базы на этом компьютере. Его служба работает независимо от окна Tray.</p>
<div class="group"><h2>Подключение к Control Center</h2>
<label for="server">Адрес Control Center</label><input id="server" placeholder="https://server.example.ru">
<div class="grid"><div><label for="token">Одноразовый код регистрации</label><input id="token" type="password" autocomplete="off"></div><div><label for="name">Название агента</label><input id="name" placeholder="Имя компьютера или агента"></div></div>
<div id="registration" class="state">Состояние регистрации: —</div>
<div class="actions" style="justify-content:flex-start;margin-top:8px"><button id="check" onclick="testConnection()">Проверить соединение</button></div><div id="test-result" class="state"></div>
</div>
<div class="group"><h2>Файловые базы</h2><label for="roots">Каталоги для поиска баз (по одному на строку)</label><div class="inline"><textarea id="roots" placeholder="C:\1C\Bases&#10;D:\Work\Bases"></textarea><button onclick="chooseFolder()">Добавить каталог…</button></div>
<label class="check"><input id="discover" type="checkbox"> Автоматически обнаруживать базы в указанных каталогах</label></div>
<div class="group"><h2>Мониторинг и служба</h2><div class="grid"><div><label for="monitor">Интервал проверки процессов (сек.)</label><input id="monitor" type="number" min="1" max="300"></div><div><label for="heartbeat">Интервал синхронизации (сек.)</label><input id="heartbeat" type="number" min="5" max="300"></div></div>
<label class="check"><input id="reconnect" type="checkbox"> Автоматически переподключаться к Control Center</label>
<label class="check"><input id="startup" type="checkbox"> Запускать службу вместе с Windows</label>
<label class="check"><input id="tls" type="checkbox"> Проверять сертификат HTTPS</label><div id="security-warning" class="state warning" hidden></div></div>
<div id="message"></div><div class="actions"><button id="save" class="primary" onclick="save()">Сохранить и подключить</button></div>
<script>
const $=id=>document.getElementById(id);
function updateSecurityWarning(){const url=$('server').value.trim().toLowerCase();const warnings=[];if(url.startsWith('http://'))warnings.push('Адрес HTTP передаёт данные без TLS.');if(url.startsWith('https://')&&!$('tls').checked)warnings.push('Проверка сертификата отключена; используйте это только в тестовой сети.');const node=$('security-warning');node.textContent=warnings.join(' ');node.hidden=warnings.length===0}
window.addEventListener('pywebviewready',async()=>{const v=await pywebview.api.initial();$('server').value=v.server_url;$('name').value=v.name;$('roots').value=(v.base_roots||[]).join('\n');$('tls').checked=v.verify_tls;$('discover').checked=v.auto_discover_bases;$('monitor').value=v.monitor_interval_seconds;$('heartbeat').value=v.heartbeat_interval;$('reconnect').checked=v.auto_reconnect;$('startup').checked=v.start_with_windows;setRegistration(v);updateSecurityWarning();$('server').addEventListener('input',updateSecurityWarning);$('tls').addEventListener('change',updateSecurityWarning);setInterval(async()=>setRegistration(await pywebview.api.registration_status()),4000)});
function setRegistration(v){const s=v.registration_state||'needs_code';const label={registered:'Зарегистрирован: индивидуальный токен сохранён',pending:'Ожидает регистрации службы',needs_code:'Требуется код регистрации',error:'Ошибка регистрации'};const node=$('registration');node.textContent='Состояние регистрации: '+(label[s]||s);node.className='state '+(s==='registered'?'success':s==='error'?'':'warning');$('token').placeholder=s==='registered'?'Код больше не нужен; оставьте поле пустым':'Введите одноразовый код'}
async function chooseFolder(){const value=await pywebview.api.choose_folder();if(value){const roots=$('roots').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);if(!roots.includes(value))roots.push(value);$('roots').value=roots.join('\n')}}
async function testConnection(){const b=$('check');b.disabled=true;b.textContent='Проверка…';$('test-result').textContent='';try{const r=await pywebview.api.test_connection({server_url:$('server').value,verify_tls:$('tls').checked});$('test-result').textContent=r.ok?'API доступен'+(r.mode?' · '+r.mode:''):r.error;$('test-result').className='state '+(r.ok?'success':'')}catch(e){$('test-result').textContent='Проверка соединения не выполнена.'}finally{b.disabled=false;b.textContent='Проверить соединение'}}
async function save(){const b=$('save');b.disabled=true;b.textContent='Сохранение…';$('message').textContent='';$('message').className='';try{const r=await pywebview.api.save({server_url:$('server').value,registration_token:$('token').value,name:$('name').value,base_roots:$('roots').value,verify_tls:$('tls').checked,auto_discover_bases:$('discover').checked,monitor_interval_seconds:$('monitor').value,heartbeat_interval:$('heartbeat').value,auto_reconnect:$('reconnect').checked,start_with_windows:$('startup').checked});$('message').textContent=r.message||r.error;$('message').className=r.ok?(r.warning?'warning':'success'):'';if(r.ok){$('token').value='';setRegistration(await pywebview.api.registration_status())}}catch(e){$('message').textContent='Не удалось сохранить настройки.'}finally{b.disabled=false;b.textContent='Сохранить и подключить'}}
</script></body></html>"""


class SetupApi:
    def __init__(self, config: AgentConfig, config_path: Path, data_dir: Path) -> None:
        self.config = config
        self.config_path = config_path
        self.data_dir = data_dir
        self.window = None

    def initial(self) -> dict[str, object]:
        status = load_json(self.data_dir / "status.json", {})
        registration_state = self._registration_state(status)
        return {
            "server_url": self.config.server_url,
            "name": self.config.name,
            "base_roots": list(self.config.base_roots),
            "verify_tls": self.config.verify_tls,
            "auto_discover_bases": self.config.auto_discover_bases,
            "monitor_interval_seconds": self.config.monitor_interval_seconds,
            "heartbeat_interval": self.config.heartbeat_interval,
            "auto_reconnect": self.config.auto_reconnect,
            "start_with_windows": self.config.start_with_windows,
            "registration_state": registration_state,
        }

    def _registration_state(self, status: dict | None = None) -> str:
        if self.config.agent_token:
            return "registered"
        status = status or load_json(self.data_dir / "status.json", {})
        if status.get("connection_state") == "ERROR" and status.get("error"):
            return "error"
        return "pending" if self.config.registration_token else "needs_code"

    def registration_status(self) -> dict[str, object]:
        try:
            self.config = AgentConfig.load(self.config_path)
        except Exception:
            pass
        status = load_json(self.data_dir / "status.json", {})
        return {
            "registration_state": self._registration_state(status),
            "error": str(status.get("error", "")),
        }

    def choose_folder(self) -> str:
        if self.window is None:
            return ""
        import webview

        result = self.window.create_file_dialog(webview.FOLDER_DIALOG, allow_multiple=False)
        return str(result[0]) if result else ""

    def test_connection(self, values: dict[str, object]) -> dict[str, object]:
        server_url = str(values.get("server_url", "")).strip().rstrip("/")
        if not server_url:
            return {"ok": False, "error": "Укажите адрес Control Center."}
        parsed = urlsplit(server_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return {"ok": False, "error": "Укажите только адрес сервера без логина, пароля, query-параметров и fragment."}
        try:
            health = AgentApiClient(
                server_url,
                verify_tls=bool(values.get("verify_tls", True)),
                timeout=6,
            ).test_connection()
        except AgentApiError as exc:
            return {"ok": False, "error": f"Не удалось подключиться к Control Center: {exc}"}
        return {"ok": True, "mode": str(health.get("mode", ""))}

    def save(self, values: dict[str, object]) -> dict[str, object]:
        server_url = str(values.get("server_url", "")).strip().rstrip("/")
        registration_token = str(values.get("registration_token", "")).strip()
        if not server_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "Укажите полный адрес Control Center с http:// или https://."}
        parsed = urlsplit(server_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return {"ok": False, "error": "В адресе сервера не указывайте логин, пароль, query-параметры или fragment."}
        if not registration_token and not self.config.agent_token:
            return {"ok": False, "error": "Введите одноразовый код регистрации."}
        if self.config.agent_token and server_url != self.config.server_url and not registration_token:
            return {"ok": False, "error": "Для другого Control Center нужен новый код регистрации."}

        raw_roots = values.get("base_roots", "")
        root_values = raw_roots if isinstance(raw_roots, list) else str(raw_roots).splitlines()
        roots = [str(root).strip() for root in root_values if str(root).strip()]
        try:
            monitor_interval = int(str(values.get("monitor_interval_seconds", 5)))
            heartbeat_interval = int(str(values.get("heartbeat_interval", 15)))
        except ValueError:
            return {"ok": False, "error": "Интервалы должны быть целыми числами."}
        if not 1 <= monitor_interval <= 300 or not 5 <= heartbeat_interval <= 300:
            return {"ok": False, "error": "Интервал проверки: 1–300 сек.; синхронизации: 5–300 сек."}

        updated = AgentConfig(
            agent_id=self.config.agent_id,
            name=str(values.get("name", "")).strip(),
            server_url=server_url,
            registration_token=registration_token or self.config.registration_token,
            agent_token="" if registration_token else self.config.agent_token,
            heartbeat_interval=heartbeat_interval,
            monitor_interval_seconds=monitor_interval,
            base_roots=roots,
            auto_discover_bases=bool(values.get("auto_discover_bases", True)),
            auto_reconnect=bool(values.get("auto_reconnect", True)),
            start_with_windows=bool(values.get("start_with_windows", True)),
            verify_tls=bool(values.get("verify_tls", True)),
        )
        previous_startup = self.config.start_with_windows
        try:
            if os.name == "nt":
                set_service_startup(updated.start_with_windows)
                if getattr(sys, "frozen", False):
                    set_tray_startup(updated.start_with_windows, sys.executable)
            updated.save(self.config_path)
        except Exception as exc:
            if os.name == "nt" and previous_startup != updated.start_with_windows:
                try:
                    set_service_startup(previous_startup)
                except Exception:
                    pass
                if getattr(sys, "frozen", False):
                    try:
                        set_tray_startup(previous_startup, sys.executable)
                    except Exception:
                        pass
            return {"ok": False, "error": f"Не удалось сохранить настройки: {exc}"}
        self.config = updated

        sync_message = "Настройки сохранены."
        transport_warning = server_url.startswith("http://") or not updated.verify_tls
        if server_url.startswith("http://"):
            sync_message += " Внимание: адрес HTTP не шифрует соединение."
        elif not updated.verify_tls:
            sync_message += " Внимание: проверка сертификата отключена; используйте это только в тестовой сети."
        if is_service_running():
            try:
                request_service_sync(self.data_dir)
                sync_message += " Запрос подключения передан службе; она обработает код и обновит состояние."
            except OSError as exc:
                sync_message += f" Служба запущена, но не удалось запросить синхронизацию: {exc}"
        elif updated.registration_token:
            sync_message += " Служба зарегистрирует агент при следующем запуске."
        return {"ok": True, "message": sync_message, "warning": transport_warning}


def main() -> int:
    try:
        import webview
    except ImportError as exc:
        raise SystemExit("Setup UI requires pywebview") from exc
    platform = current_platform()
    data_dir = platform.paths.data_dir()
    config_path = data_dir / "config" / "agent.json"
    api = SetupApi(AgentConfig.load(config_path), config_path, data_dir)
    api.window = webview.create_window(
        "1C Session Control — Client Agent settings",
        html=PAGE,
        js_api=api,
        width=760,
        height=820,
        min_size=(640, 650),
        text_select=True,
    )
    webview.start(gui="edgechromium", private_mode=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
