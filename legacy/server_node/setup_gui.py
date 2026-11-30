"""Archived mixed first-run wizard; excluded from builds."""
from __future__ import annotations

from server_node.local_config import _find_rac
from server_node.paths import config_path
from server_node.storage import NodeConfig


PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>:root{color-scheme:dark;font-family:"Segoe UI",sans-serif;background:#0b1017;color:#edf4ff}*{box-sizing:border-box}body{margin:0;padding:28px}h1{margin:0 0 6px;font-size:24px}p{margin:0 0 22px;color:#8fa1b8}label{display:block;margin:12px 0 7px;color:#b9c7d8;font-size:13px}.grid{display:grid;grid-template-columns:1fr 140px;gap:10px}input{width:100%;padding:10px 12px;border:1px solid #293647;border-radius:8px;background:#0d141e;color:#fff;outline:none}input:focus{border-color:#3888ff;box-shadow:0 0 0 3px #1b5ca033}.check{display:flex;align-items:center;gap:9px;margin-top:16px}.check input{width:auto}button{border:1px solid #2878ed;border-radius:8px;padding:10px 18px;color:#fff;background:#2878ed;cursor:pointer;font-weight:600}.actions{display:flex;justify-content:flex-end;margin-top:22px}#message{min-height:20px;margin-top:12px;font-size:13px;color:#ff9d9d}</style></head><body>
<h1>Первоначальная настройка Server Node</h1><p>Сначала настройте локальный RAS. Подключение к Control Center можно добавить сейчас или позже в основной панели.</p>
<label>Адрес Control Center <small>(необязательно)</small></label><input id="center" placeholder="http://192.168.1.10:8000">
<label>Код регистрации Server Node <small>(нужен только при подключении к центру)</small></label><input id="token" type="password" autocomplete="off">
<label>Название узла</label><input id="name" placeholder="Например, SERVER-1C-01">
<label>Путь к rac.exe</label><input id="rac" placeholder="Можно оставить пустым для автоматического поиска">
<div class="grid"><div><label>Адрес локального RAS</label><input id="host" value="127.0.0.1"></div><div><label>Порт</label><input id="port" type="number" value="1545"></div></div>
<p style="margin-top:16px">Логин и пароль администратора кластера вводятся в локальной панели после запуска. Они не сохраняются и не передаются в Control Center.</p>
<label class="check"><input id="tls" type="checkbox" checked> Проверять сертификат HTTPS</label>
<div id="message"></div><div class="actions"><button onclick="save()">Сохранить</button></div>
<script>window.addEventListener('pywebviewready',async()=>{const v=await pywebview.api.initial();center.value=v.center_url;name.value=v.name;rac.value=v.rac_path;host.value=v.ras_host;port.value=v.ras_port;tls.checked=v.verify_tls;token.placeholder=v.registered?'Оставьте пустым, чтобы сохранить регистрацию':'Введите код, если указан адрес центра'});async function save(){message.textContent='';message.style.color='#ff9d9d';const r=await pywebview.api.save({center_url:center.value,registration_token:token.value,name:name.value,rac_path:rac.value,ras_host:host.value,ras_port:port.value,verify_tls:tls.checked});if(!r.ok){message.textContent=r.error;return}message.style.color='#65d58a';message.textContent='Настройки сохранены. Открывается основная панель…';setTimeout(()=>pywebview.api.close(),500)}</script></body></html>"""


class SetupApi:
    def __init__(self) -> None:
        self.path = config_path()
        self.config = NodeConfig.load(self.path)

    def initial(self) -> dict:
        return {
            "center_url": self.config.center_url,
            "name": self.config.name,
            "rac_path": self.config.rac_path,
            "ras_host": self.config.ras_host,
            "ras_port": self.config.ras_port,
            "verify_tls": self.config.verify_tls,
            "registered": bool(self.config.node_token),
        }

    def save(self, values: dict) -> dict:
        center = str(values.get("center_url", "")).strip().rstrip("/")
        registration = str(values.get("registration_token", "")).strip()
        host = str(values.get("ras_host", "")).strip()
        if center and not registration and not self.config.node_token:
            return {"ok": False, "error": "Укажите код регистрации Server Node."}
        if not host:
            return {"ok": False, "error": "Укажите адрес локального RAS."}
        try:
            port = int(values.get("ras_port", 1545))
            if not 1 <= port <= 65535:
                raise ValueError
            rac_value = str(values.get("rac_path", "")).strip()
            rac_path = str(_find_rac(rac_value))
        except ValueError:
            return {"ok": False, "error": "Порт RAS должен быть от 1 до 65535."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self.config.center_url = center
        self.config.center_enabled = bool(center)
        if registration:
            self.config.registration_token = registration
            self.config.node_token = ""
        self.config.name = str(values.get("name", "")).strip()
        self.config.rac_path = rac_path
        self.config.ras_host = host
        self.config.ras_port = port
        self.config.cluster_user = ""
        self.config.cluster_password = ""
        self.config.verify_tls = bool(values.get("verify_tls", True))
        try:
            self.config.save(self.path)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось сохранить настройки: {exc}"}
        return {"ok": True}

    def close(self) -> dict:
        import webview

        if webview.windows:
            webview.windows[0].destroy()
        return {"ok": True}


def main() -> int:
    import webview
    api = SetupApi()
    webview.create_window("Настройка 1C Session Control Server Node", html=PAGE, js_api=api, width=720, height=790, min_size=(640, 700), text_select=True)
    webview.start(gui="edgechromium", private_mode=False)
    return 0
