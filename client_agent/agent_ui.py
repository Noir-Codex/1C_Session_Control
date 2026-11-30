from __future__ import annotations

from pathlib import Path
from typing import Any

from client_agent.ipc import request_service_sync
from client_agent.platform import current_platform
from client_agent.service_control import is_user_admin, query_service_state
from client_agent.storage.config import load_json


PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark;font-family:"Segoe UI",sans-serif;background:#0d1117;color:#f0f6fc;--panel:#161b22;--border:#30363d;--muted:#8b949e;--accent:#2f81f7;--good:#3fb950;--warn:#d29922;--bad:#f85149;--off:#6e7681}
*{box-sizing:border-box}body{margin:0;background:#0d1117}header{height:62px;display:flex;align-items:center;justify-content:space-between;padding:0 22px;border-bottom:1px solid var(--border);background:#090d13}header strong{font-size:16px}header small{color:var(--muted);margin-left:10px}.actions{display:flex;gap:8px}button{height:36px;padding:0 13px;border:1px solid var(--border);border-radius:6px;background:#21262d;color:#f0f6fc;font:inherit;cursor:pointer}button.primary{background:var(--accent);border-color:var(--accent)}button:disabled{opacity:.55;cursor:wait}nav{display:flex;gap:3px;padding:10px 22px;border-bottom:1px solid var(--border)}nav button{height:34px;background:transparent;border-color:transparent;color:var(--muted)}nav button.active{background:#161b22;color:#f0f6fc;border-color:var(--border)}main{padding:18px 22px;max-width:1120px;margin:auto}.grid{display:grid;grid-template-columns:repeat(4,minmax(140px,1fr));gap:10px;margin-bottom:12px}.panel,.metric{border:1px solid var(--border);background:var(--panel);border-radius:8px}.metric{padding:13px 15px}.metric label{display:block;color:var(--muted);font-size:12px;margin-bottom:7px}.metric strong{font-size:18px}.panel{padding:15px;margin-top:12px}.panel h2{font-size:14px;margin:0 0 12px}.statusline{display:flex;align-items:center;gap:9px}.dot{width:9px;height:9px;border-radius:50%;background:var(--off)}.dot.online{background:var(--good)}.dot.warning{background:var(--warn)}.dot.error{background:var(--bad)}.dot.connecting{background:var(--accent)}.dot.offline,.dot.disabled{background:var(--off)}.muted{color:var(--muted)}.error{color:#ff7b72}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:10px 11px;border-bottom:1px solid var(--border);white-space:nowrap}th{color:#b1bac4;font-weight:600;background:#11161d}tbody tr:last-child td{border-bottom:0}.empty{padding:20px;color:var(--muted);text-align:center}.badge{display:inline-block;border-radius:999px;padding:3px 8px;background:#21262d;color:#b1bac4}.badge.good{color:#7ee787;background:#12261a}.badge.warn{color:#e3b341;background:#2b2111}.badge.bad{color:#ff7b72;background:#321b1b}.section{display:none}.section.active{display:block}.actions-row{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}.version{color:var(--muted)}@media(max-width:760px){header{padding:0 12px}.grid{grid-template-columns:repeat(2,minmax(120px,1fr))}main{padding:13px}nav{padding:8px 12px;overflow:auto}.actions{gap:4px}button{padding:0 9px}}
</style></head><body>
<header><div><strong>1C Session Control — Client Agent</strong><small id="version"></small></div><div class="actions"><button id="sync" class="primary" onclick="manualSync()">Синхронизировать</button></div></header>
<nav><button data-page="state" onclick="selectPage('state')">Состояние</button><button data-page="bases" onclick="selectPage('bases')">Файловые базы</button><button data-page="sessions" onclick="selectPage('sessions')">Активные сеансы</button><button data-page="about" onclick="selectPage('about')">О программе</button></nav>
<main><div id="details-note" class="panel muted" hidden>Подробные сведения о базах и сеансах доступны только администратору Windows.</div>
<section id="page-state" class="section"><div class="grid">
<div class="metric"><label>Служба</label><strong id="service">—</strong></div>
<div class="metric"><label>Control Center</label><strong class="statusline"><i id="state-dot" class="dot"></i><span id="connection">—</span></strong></div>
<div class="metric"><label>Файловые базы</label><strong id="base-count">0</strong></div>
<div class="metric"><label>Активные сеансы</label><strong id="session-count">0</strong></div>
</div><div class="panel"><h2>Синхронизация и контроль</h2><div>Последняя синхронизация: <span id="last-sync" class="muted">—</span></div><div style="margin-top:8px">Локальный сбор: <span id="last-scan" class="muted">—</span></div><div style="margin-top:8px">Контроль: <span id="control" class="badge">—</span></div><div id="state-error" class="error" style="margin-top:8px"></div><div id="service-note" class="muted" style="margin-top:8px"></div></div>
</section>
<section id="page-bases" class="section"><div class="panel"><h2>Файловые базы на этом компьютере</h2><div class="table-wrap"><table><thead><tr><th>Название</th><th>Путь</th><th>Пользователь</th><th>Активный процесс</th><th>Сеансы</th><th>Компания</th><th>Контроль</th></tr></thead><tbody id="bases"></tbody></table></div><div id="bases-empty" class="empty" hidden>Файловые базы пока не обнаружены.</div></div></section>
<section id="page-sessions" class="section"><div class="panel"><h2>Активные сеансы</h2><div class="table-wrap"><table><thead><tr><th>База</th><th>Пользователь</th><th>Windows-сеанс</th><th>PID</th><th>Начало</th><th>Длительность</th></tr></thead><tbody id="sessions"></tbody></table></div><div id="sessions-empty" class="empty" hidden>Активных сеансов нет.</div></div></section>
<section id="page-about" class="section"><div class="panel"><h2>О программе</h2><div class="table-wrap"><table><tbody id="about"></tbody></table></div></div></section>
</main>
<script>
const labels={ONLINE:'Подключён',WARNING:'Предупреждение',ERROR:'Ошибка',CONNECTING:'Подключение…',OFFLINE:'Нет связи',DISABLED:'Отключён'};
const serviceLabels={running:'Работает',stopped:'Остановлена',not_installed:'Не установлена',unknown:'Не удалось определить'};
function safeCell(row,value){const cell=document.createElement('td');cell.textContent=value==null?'—':String(value);row.appendChild(cell)}
function formatTime(value){if(!value)return '—';const d=new Date(value);return Number.isNaN(d.getTime())?String(value):d.toLocaleString()}
function selectPage(page){document.querySelectorAll('.section').forEach(x=>x.classList.toggle('active',x.id==='page-'+page));document.querySelectorAll('nav button').forEach(x=>x.classList.toggle('active',x.dataset.page===page))}
function render(data){const s=data.status||{},snap=data.snapshot||{},state=data.service_state==='running'?(s.connection_state||'DISABLED'):'DISABLED';document.getElementById('details-note').hidden=data.details_available!==false;document.getElementById('version').textContent='Версия '+(s.agent_version||'—');document.getElementById('service').textContent=serviceLabels[data.service_state]||serviceLabels.unknown;document.getElementById('connection').textContent=labels[state]||state;document.getElementById('state-dot').className='dot '+state.toLowerCase();document.getElementById('base-count').textContent=s.base_count??(snap.bases||[]).length;document.getElementById('session-count').textContent=s.session_count??(snap.sessions||[]).length;document.getElementById('last-sync').textContent=formatTime(s.last_sync);document.getElementById('last-scan').textContent=formatTime(s.last_scan);document.getElementById('control').textContent=s.control_enabled?'Включён':'Выключен';document.getElementById('control').className='badge '+(s.control_enabled?'good':'');document.getElementById('state-error').textContent=s.error||'';document.getElementById('service-note').textContent=data.service_state==='running'?'Локальный мониторинг работает независимо от Control Center.':data.service_state==='stopped'?'Служба остановлена. Окно Tray не запускает отдельный мониторинг.':'';
const baseBody=document.getElementById('bases');baseBody.replaceChildren();const policy=snap.policy||{};const companyByBase=new Map();for(const company of policy.companies||[]){for(const base of company.bases||[]){if(base&&base.base_id)companyByBase.set(String(base.base_id),company)}}const sessionsByBase=new Map();for(const session of snap.sessions||[]){const key=String(session.base_id||'');if(!sessionsByBase.has(key))sessionsByBase.set(key,[]);sessionsByBase.get(key).push(session)}for(const b of snap.bases||[]){const row=document.createElement('tr');const company=companyByBase.get(String(b.base_id))||policy;const companyLabel=company.company_name||(company.company_id?'Компания #'+company.company_id:'Не назначена');const sessions=sessionsByBase.get(String(b.base_id))||[];safeCell(row,b.name);safeCell(row,b.path);safeCell(row,[...new Set(sessions.map(x=>x.user_name).filter(Boolean))].join(', ')||'—');safeCell(row,sessions.map(x=>(x.application||'1C')+' · PID '+(x.process_id||'—')).join(', ')||'Не запущен');safeCell(row,sessions.length);safeCell(row,companyLabel);safeCell(row,company.control_enabled?'Включён':'Выключен');baseBody.appendChild(row)}document.getElementById('bases-empty').hidden=(snap.bases||[]).length>0;
const sessionBody=document.getElementById('sessions');sessionBody.replaceChildren();for(const s1 of snap.sessions||[]){const row=document.createElement('tr');safeCell(row,s1.base_name);safeCell(row,s1.user_name);safeCell(row,s1.windows_session_id||s1.session_id);safeCell(row,s1.process_id);safeCell(row,formatTime(s1.started_at));let duration='—';if(s1.started_at){const d=Date.parse(s1.started_at);if(!Number.isNaN(d)){const sec=Math.max(0,Math.floor((Date.now()-d)/1000));duration=Math.floor(sec/3600)+' ч '+Math.floor((sec%3600)/60)+' мин'}}safeCell(row,duration);sessionBody.appendChild(row)}document.getElementById('sessions-empty').hidden=(snap.sessions||[]).length>0;
const about=document.getElementById('about');about.replaceChildren();for(const [k,v] of [['Версия',s.agent_version],['Build',s.build||s.agent_version],['Protocol version',s.protocol_version],['ОС',s.os_version],['Component ID',s.agent_id]]){const row=document.createElement('tr');safeCell(row,k);safeCell(row,v||'—');about.appendChild(row)}}
async function refresh(){try{render(await pywebview.api.snapshot())}catch(e){document.getElementById('state-error').textContent='Не удалось загрузить состояние агента.'}}
async function manualSync(){const button=document.getElementById('sync');button.disabled=true;button.textContent='Отправка запроса…';try{const r=await pywebview.api.manual_sync();document.getElementById('state-error').textContent=r.message;setTimeout(()=>document.getElementById('state-error').textContent='',5000)}catch(e){document.getElementById('state-error').textContent='Не удалось отправить запрос синхронизации.'}finally{button.disabled=false;button.textContent='Синхронизировать'}}
window.addEventListener('pywebviewready',async()=>{selectPage(await pywebview.api.initial_page());await refresh();setInterval(refresh,5000)});
</script></body></html>"""


class AgentUiApi:
    def __init__(self, data_dir: Path, initial_page: str = "state") -> None:
        self.data_dir = data_dir
        self.initial = initial_page if initial_page in {"state", "bases", "sessions", "about"} else "state"

    def initial_page(self) -> str:
        return self.initial

    def snapshot(self) -> dict[str, Any]:
        details_available = is_user_admin()
        return {
            "status": load_json(self.data_dir / "status.json", {}),
            "snapshot": (
                load_json(self.data_dir / "snapshot.json", {"bases": [], "sessions": []})
                if details_available
                else {"bases": [], "sessions": []}
            ),
            "details_available": details_available,
            "service_state": query_service_state(),
        }

    def manual_sync(self) -> dict[str, Any]:
        state = query_service_state()
        if state != "running":
            return {"ok": False, "message": "Служба Client Agent не запущена. Запрос синхронизации не отправлен."}
        try:
            request_service_sync(self.data_dir)
        except OSError as exc:
            return {"ok": False, "message": f"Не удалось передать запрос службе: {exc}"}
        return {"ok": True, "message": "Запрос передан службе. Она обновит состояние при ближайшем цикле."}


def main(initial_page: str = "state") -> int:
    try:
        import webview
    except ImportError as exc:
        raise SystemExit("Status UI requires pywebview") from exc
    platform = current_platform()
    api = AgentUiApi(platform.paths.data_dir(), initial_page)
    webview.create_window(
        "1C Session Control — Client Agent",
        html=PAGE,
        js_api=api,
        width=980,
        height=700,
        min_size=(700, 520),
        text_select=True,
    )
    webview.start(gui="edgechromium", private_mode=False)
    return 0
