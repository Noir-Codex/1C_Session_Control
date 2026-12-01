// Server Node snapshot refresh. This file is loaded only by Server Node.
(() => {
  const body = document.body;
  if (body.dataset.appRole !== 'server_node') return;

  if (body.dataset.page === 'control-center') {
    const stateLabel = document.querySelector('[data-cc-link-state]');
    const stateMessage = document.querySelector('[data-cc-link-message]');
    const registrationState = document.querySelector('[data-cc-registration-state]');
    const lastSync = document.querySelector('[data-cc-last-sync]');
    const centerUrl = document.querySelector('[data-cc-center-url]');
    const disabledAlert = document.querySelector('[data-cc-disabled-alert]');
    const formStatus = document.querySelector('[data-cc-form-status]');
    const formStatusDot = document.querySelector('[data-cc-form-status-dot]');
    const formStatusLabel = document.querySelector('[data-cc-form-status-label]');
    const disconnectForm = document.querySelector('[data-cc-disconnect-form]');
    let statusRequestRunning = false;

    const localDateTime = value => {
      if (!value) return '—';
      const date = new Date(value);
      if (Number.isNaN(date.getTime())) return value;
      return date.toLocaleString('ru-RU', {
        day: '2-digit', month: '2-digit', year: 'numeric',
        hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
      }).replace(',', '');
    };

    const renderControlCenterStatus = status => {
      const nodeEnabled = status.node_enabled !== false;
      const online = status.online === true;
      const enabled = status.enabled === true;
      const stateText = !nodeEnabled
        ? 'Отключён в Control Center'
        : online
          ? 'Подключён'
          : enabled
            ? 'Нет связи'
            : 'Отключён';
      const formText = !nodeEnabled
        ? 'Отключён в Control Center'
        : online
          ? 'В сети'
          : enabled
            ? 'Ожидание связи'
            : 'Выключено';
      const tone = !nodeEnabled ? 'warning' : online ? 'success' : enabled ? 'warning' : 'neutral';
      const message = String(status.state_message || status.error || (
        !nodeEnabled
          ? 'Удалённое управление отключено; локальный мониторинг продолжает работать.'
          : online
            ? 'Состояние получено от Control Center.'
            : enabled
              ? 'Нет свежей связи с Control Center.'
              : 'Локальная связь отключена; локальный мониторинг продолжает работать.'
      ));

      if (stateLabel) {
        stateLabel.textContent = stateText;
        stateLabel.classList.remove('warning-text', 'success-text', 'muted');
        stateLabel.classList.add(tone === 'warning' ? 'warning-text' : tone === 'success' ? 'success-text' : 'muted');
      }
      if (stateMessage) stateMessage.textContent = message;
      if (registrationState) registrationState.textContent = status.registered === true ? 'Готова' : 'Не выполнена';
      if (lastSync) {
        lastSync.dataset.timestamp = status.last_sync || '';
        lastSync.textContent = localDateTime(status.last_sync);
      }
      if (centerUrl) centerUrl.textContent = status.center_url || 'Адрес не задан';
      if (disabledAlert) disabledAlert.hidden = nodeEnabled;
      if (formStatus) formStatus.className = `badge ${tone}`;
      if (formStatusDot) formStatusDot.className = `status-dot ${tone}`;
      if (formStatusLabel) formStatusLabel.textContent = formText;
      if (disconnectForm) disconnectForm.hidden = !enabled || !nodeEnabled;
    };

    const pollControlCenterStatus = async () => {
      if (statusRequestRunning) return;
      statusRequestRunning = true;
      try {
        const response = await fetch('/api/control-center/status', {cache: 'no-store'});
        if (!response.ok) return;
        const status = await response.json();
        renderControlCenterStatus(status);
      } catch (_error) {
        // Keep the last known status visible; polling is best-effort.
      } finally {
        statusRequestRunning = false;
      }
    };

    pollControlCenterStatus();
    window.setInterval(pollControlCenterStatus, 5000);
  }

  const refreshButton = document.querySelector('[data-refresh-button]');
  const refreshLabel = refreshButton?.querySelector('span');
  const statusDot = document.querySelector('[data-node-ras-dot]');
  const statusLabel = document.querySelector('[data-node-ras-label]');
  const updatedLabel = document.querySelector('[data-node-updated-label]');
  let lastSignature = '';
  let pendingReload = false;
  let manualRefreshRunning = false;

  const stableSnapshot = state => JSON.stringify({
    servers: (state.servers || []).map(server => ({
      name: server.server_name || '',
      endpoint: server.endpoint || '',
      clusters: (server.clusters || []).map(item => {
        const cluster = item.cluster || {};
        return {
          id: cluster.id || '',
          name: cluster.name || '',
          host: cluster.host || '',
          port: cluster.port || '',
          bases: (item.infobases || []).map(base => [base.id || '', base.name || '', base.db_name || '']),
          sessions: (item.sessions || []).map(session => [
            session.id || '', session.infobase_id || '', session.infobase_name || '',
            session.user_name || '', session.host || '', session.client_ip || '',
            session.app_id || '', session.started_at || '',
          ]),
        };
      }),
    })),
    errors: (state.errors || []).map(item => [item.endpoint || '', item.error || '']).sort((a, b) => a[0].localeCompare(b[0])),
  });

  const formIsDirty = form => [...form.elements].some(control => {
    if (!control.matches('input, select, textarea') || control.type === 'hidden' || control.disabled) return false;
    if (control.type === 'checkbox' || control.type === 'radio') return control.checked !== control.defaultChecked;
    if (control instanceof HTMLSelectElement) return [...control.options].some(option => option.selected !== option.defaultSelected);
    return control.value !== control.defaultValue;
  });

  const userIsWorking = () => {
    if (document.querySelector('dialog[open]')) return true;
    const active = document.activeElement;
    if (active?.matches('input, select, textarea, [contenteditable="true"]') && active.closest('form')) return true;
    // Closed dialogs remain in the DOM. Their default filter selects can look
    // dirty to the browser even though the user has never opened the dialog.
    // Only a visible, edited form should pause the automatic snapshot refresh.
    return [...document.querySelectorAll('form')]
      .some(form => form.getClientRects().length > 0 && formIsDirty(form));
  };

  const updateStatus = state => {
    const hasErrors = (state.errors || []).length > 0;
    const hasData = Boolean(state.last_updated);
    if (statusDot) statusDot.className = `status-dot ${hasErrors ? 'danger' : hasData ? 'success' : 'loading'}`;
    if (statusLabel) statusLabel.textContent = hasErrors ? 'Проблема подключения к RAS' : hasData ? 'RAS подключен' : 'RAS ожидает настройки';
    if (updatedLabel) {
      if (hasErrors) updatedLabel.textContent = 'Проверьте подключение и журнал';
      else if (state.last_updated) updatedLabel.textContent = `Обновлено: ${new Date(state.last_updated).toLocaleTimeString('ru-RU')}`;
      else updatedLabel.textContent = 'Мониторинг ещё не начат';
    }
    const footer = document.querySelector('.sidebar-footer .ras-compact');
    if (footer) {
      const dot = footer.querySelector('.status-dot');
      const strong = footer.querySelector('strong');
      if (dot) dot.className = `status-dot ${hasErrors ? 'danger' : hasData ? 'success' : 'loading'}`;
      if (strong) strong.textContent = hasErrors ? 'Ошибка RAS' : hasData ? 'RAS подключен' : 'RAS ожидает настройки';
    }
  };

  const safeReload = () => {
    if (!pendingReload || userIsWorking()) return;
    pendingReload = false;
    window.location.reload();
  };

  const readSnapshot = async () => {
    const response = await fetch('/api/snapshots', {cache: 'no-store'});
    if (response.status === 401) {
      window.location.reload();
      return null;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  };

  const inspectSnapshot = async ({initial = false} = {}) => {
    const state = await readSnapshot();
    if (!state) return;
    body.dataset.revision = String(state.revision || 0);
    updateStatus(state);
    const signature = stableSnapshot(state);
    if (!lastSignature) {
      lastSignature = signature;
      if (initial && Number(state.revision || 0) > initialRevision) pendingReload = true;
    } else if (signature !== lastSignature) {
      lastSignature = signature;
      pendingReload = true;
    }
    safeReload();
  };

  const setRefreshMessage = message => {
    if (updatedLabel) updatedLabel.textContent = message;
  };

  refreshButton?.addEventListener('click', async event => {
    event.preventDefault();
    if (manualRefreshRunning) return;
    manualRefreshRunning = true;
    const originalLabel = refreshLabel?.textContent || 'Обновить';
    const beforeRevision = Number(body.dataset.revision || 0);
    refreshButton.disabled = true;
    if (refreshLabel) refreshLabel.textContent = 'Обновление…';
    try {
      const response = await fetch('/api/refresh', {method: 'POST'});
      if (response.status === 401) { window.location.reload(); return; }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const deadline = Date.now() + 10000;
      let completed = false;
      while (Date.now() < deadline) {
        await new Promise(resolve => window.setTimeout(resolve, 300));
        const state = await readSnapshot();
        if (!state) return;
        updateStatus(state);
        if (Number(state.revision || 0) > beforeRevision) {
          body.dataset.revision = String(state.revision);
          const signature = stableSnapshot(state);
          if (lastSignature && signature !== lastSignature) pendingReload = true;
          lastSignature = signature;
          completed = true;
          break;
        }
      }
      if (completed) {
        if (updatedLabel) setRefreshMessage('Обновление завершено');
        safeReload();
      } else {
        setRefreshMessage('RAS не ответил на запрос обновления');
      }
    } catch (_error) {
      setRefreshMessage('Не удалось обновить данные');
    } finally {
      manualRefreshRunning = false;
      refreshButton.disabled = false;
      if (refreshLabel) refreshLabel.textContent = originalLabel;
      window.setTimeout(() => inspectSnapshot().catch(() => {}), 900);
    }
  });

  document.addEventListener('focusout', () => window.setTimeout(safeReload, 0), true);
  document.addEventListener('change', () => window.setTimeout(safeReload, 0), true);
  document.addEventListener('close', () => window.setTimeout(safeReload, 0), true);

  const initialRevision = Number(body.dataset.revision || 0);
  inspectSnapshot({initial: true}).catch(() => {});
  window.setInterval(() => inspectSnapshot().catch(() => {}), 2000);
})();
