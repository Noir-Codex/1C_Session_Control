from __future__ import annotations

from server_node.local_config import _find_rac
from server_node.paths import config_path
from server_node.storage import NodeConfig


PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>:root{color-scheme:dark;font-family:"Segoe UI",sans-serif;background:#0c1118;color:#eef3f9}*{box-sizing:border-box}body{margin:0;padding:32px;background:#0c1118}main{max-width:680px;margin:auto}h1{margin:0 0 8px;font-size:26px;font-weight:600}p{margin:0 0 28px;color:#91a1b5;line-height:1.5}.panel{padding:24px;border:1px solid #273240;border-radius:14px;background:#141b24}.field{display:block;margin-bottom:18px}.field span{display:block;margin-bottom:8px;color:#b8c4d2;font-size:13px}.grid{display:grid;grid-template-columns:1fr 140px;gap:12px}input{width:100%;padding:11px 12px;border:1px solid #303d4d;border-radius:9px;background:#0d141d;color:#fff;outline:none}input:focus{border-color:#4b93ef;box-shadow:0 0 0 3px rgba(75,147,239,.18)}.note{display:flex;gap:10px;margin:6px 0 0;padding:14px;border-radius:10px;background:#101721;color:#91a1b5;font-size:13px}.dot{width:8px;height:8px;margin-top:6px;border-radius:50%;background:#4b93ef;flex:none}.actions{display:flex;align-items:center;justify-content:space-between;margin-top:22px}button{padding:11px 20px;border:1px solid #4b93ef;border-radius:9px;background:#4b93ef;color:#07111e;font-weight:600;cursor:pointer}#message{color:#ef8e8e;font-size:13px}</style></head><body><main>
<h1>Настройка локального сервера 1С</h1><p>Укажите, как Server Node подключается к RAS на этом компьютере. Связь с Control Center настраивается отдельно после запуска.</p>
<section class="panel"><label class="field"><span>Путь к rac.exe</span><input id="rac" placeholder="Например, C:\Program Files\1cv8\8.3.xx.xxxx\bin\rac.exe"></label><label class="field"><span>Название подключения</span><input id="name" value="Локальный сервер 1С"></label><div class="grid"><label class="field"><span>Адрес RAS</span><input id="host" value="127.0.0.1"></label><label class="field"><span>Порт RAS</span><input id="port" type="number" min="1" max="65535" value="1545"></label></div><div class="note"><span class="dot"></span><span>Логин и пароль администратора кластера будут запрошены в локальной панели. Они не сохраняются на диске.</span></div><div class="actions"><span id="message"></span><button type="button" onclick="save()">Сохранить и запустить</button></div></section></main>
<script>const field=id=>document.getElementById(id);window.addEventListener('pywebviewready',async()=>{const v=await pywebview.api.initial();field('rac').value=v.rac_path;field('name').value=v.ras_name;field('host').value=v.ras_host;field('port').value=v.ras_port});async function save(){const message=field('message');message.textContent='';const r=await pywebview.api.save({rac_path:field('rac').value,ras_name:field('name').value,ras_host:field('host').value,ras_port:field('port').value});if(!r.ok){message.textContent=r.error;return}message.style.color='#72ce91';message.textContent='Настройки сохранены';setTimeout(()=>pywebview.api.close(),350)}</script></body></html>"""


class SetupApi:
    def __init__(self) -> None:
        self.path = config_path()
        self.config = NodeConfig.load(self.path)

    def initial(self) -> dict[str, object]:
        return {"rac_path": self.config.rac_path, "ras_name": self.config.ras_name, "ras_host": self.config.ras_host, "ras_port": self.config.ras_port}

    def save(self, values: dict) -> dict[str, object]:
        host = str(values.get("ras_host", "")).strip()
        name = str(values.get("ras_name", "")).strip()
        if not host:
            return {"ok": False, "error": "Укажите адрес RAS"}
        if not name:
            return {"ok": False, "error": "Укажите название подключения"}
        try:
            port = int(values.get("ras_port", 1545))
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            return {"ok": False, "error": "Порт RAS должен быть от 1 до 65535"}
        try:
            rac_path = str(_find_rac(str(values.get("rac_path", "")).strip()))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self.config.rac_path = rac_path
        self.config.ras_name = name
        self.config.ras_host = host
        self.config.ras_port = port
        self.config.local_setup_complete = True
        self.config.cluster_user = ""
        self.config.cluster_password = ""
        try:
            self.config.save(self.path)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось сохранить настройки: {exc}"}
        # Destroying a pywebview window synchronously inside its API callback
        # can keep the event loop alive. Close it from a short-lived timer.
        import threading
        threading.Timer(0.25, self._destroy_window).start()
        return {"ok": True}

    @staticmethod
    def _destroy_window() -> None:
        import webview
        if webview.windows:
            webview.windows[0].destroy()

    @staticmethod
    def close() -> dict[str, bool]:
        SetupApi._destroy_window()
        return {"ok": True}


def main() -> int:
    import webview
    webview.create_window("Первоначальная настройка — 1C Session Control Server Node", html=PAGE, js_api=SetupApi(), width=760, height=650, min_size=(660, 560), text_select=True)
    webview.start(gui="edgechromium", private_mode=False)
    return 0
