// Shared progressive enhancement.
(() => {
  const body = document.body;
  const initialBaseCount = Number(body.dataset.initialBases || 0);
  const isControlCenter = body.dataset.appRole === 'control_center';
  const isServerNode = body.dataset.appRole === 'server_node';
  const isCompanyListPage = body.dataset.page === 'companies' && !body.dataset.companyId;
  const isNodeListPage = isControlCenter && body.dataset.page === 'nodes' && !document.querySelector('[data-component-detail]');
  const isAgentListPage = isControlCenter && body.dataset.page === 'agents' && !document.querySelector('[data-component-detail]');
  const ensureToastStack = () => {
    let stack = document.querySelector('[data-toast-stack]');
    if (!stack) {
      stack = document.createElement('div');
      stack.className = 'toast-stack';
      stack.dataset.toastStack = 'true';
      stack.setAttribute('role', 'region');
      stack.setAttribute('aria-label', 'Уведомления');
      stack.setAttribute('aria-live', 'polite');
      stack.setAttribute('aria-relevant', 'additions text');
      body.appendChild(stack);
    }
    const pageBody = document.querySelector('.page-body');
    if (pageBody && stack.parentElement !== pageBody) pageBody.prepend(stack);
    return stack;
  };

  const prefersReducedMotion = () =>
    Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  const dismissToast = toast => {
    if (!toast?.isConnected) return;
    if (prefersReducedMotion()) {
      toast.remove();
      return;
    }
    toast.classList.add('toast-hiding');
    window.setTimeout(() => toast.remove(), 180);
  };

  // Automatic page reloads (new sessions, component changes) must not replay
  // the same notification: remember recently shown keys for this tab.
  const TOAST_REPEAT_WINDOW_MS = 15000;
  const MAX_VISIBLE_TOASTS = 3;
  const recentToastKeys = () => {
    try {
      const value = JSON.parse(window.sessionStorage.getItem('sessionControlRecentToasts') || '{}');
      return value && typeof value === 'object' ? value : {};
    } catch (_error) {
      return {};
    }
  };
  const toastShownRecently = key => {
    if (!key) return false;
    const now = Date.now();
    const recent = recentToastKeys();
    Object.keys(recent).forEach(item => { if (now - Number(recent[item]) > TOAST_REPEAT_WINDOW_MS) delete recent[item]; });
    const repeated = Object.prototype.hasOwnProperty.call(recent, key);
    recent[key] = now;
    try {
      window.sessionStorage.setItem('sessionControlRecentToasts', JSON.stringify(recent));
    } catch (_error) {
      // Storage may be unavailable; the visible-stack check still applies.
    }
    return repeated;
  };

  const mountToast = (toast, duration = 5500, {allowRepeat = false} = {}) => {
    const stack = ensureToastStack();
    const duplicate = toast.dataset.toastKey
      ? [...stack.querySelectorAll('.alert')].find(item => item.dataset.toastKey === toast.dataset.toastKey)
      : null;
    if (duplicate) return duplicate;
    if (toastShownRecently(toast.dataset.toastKey) && !allowRepeat) {
      toast.remove();
      return null;
    }
    const visible = [...stack.querySelectorAll('.alert:not(.toast-hiding)')];
    visible.slice(0, Math.max(0, visible.length - MAX_VISIBLE_TOASTS + 1)).forEach(item => item.remove());
    toast.classList.add('toast');
    let close = toast.querySelector('.toast-dismiss');
    if (!close) {
      close = document.createElement('button');
      close.type = 'button';
      close.className = 'toast-dismiss';
      close.textContent = '×';
      close.setAttribute('aria-label', 'Закрыть уведомление');
      toast.appendChild(close);
    }
    close.addEventListener('click', () => dismissToast(toast));
    stack.appendChild(toast);
    if (prefersReducedMotion()) toast.classList.remove('toast-enter');
    else window.requestAnimationFrame(() => toast.classList.remove('toast-enter'));

    let remaining = duration;
    let timer = 0;
    let startedAt = 0;
    const startTimer = () => {
      if (timer || !toast.isConnected || toast.matches(':hover') || toast.contains(document.activeElement)) return;
      startedAt = Date.now();
      timer = window.setTimeout(() => dismissToast(toast), Math.max(0, remaining));
    };
    const pauseTimer = () => {
      if (!timer) return;
      window.clearTimeout(timer);
      timer = 0;
      remaining = Math.max(0, remaining - (Date.now() - startedAt));
    };
    toast.addEventListener('pointerenter', pauseTimer);
    toast.addEventListener('pointerleave', startTimer);
    toast.addEventListener('focusin', pauseTimer);
    toast.addEventListener('focusout', event => {
      if (!toast.contains(event.relatedTarget)) startTimer();
    });
    startTimer();
    return toast;
  };

  const showToast = (message, type = 'info', duration = null, options = {}) => {
    const kind = ['success', 'warning', 'danger', 'info'].includes(type) ? type : 'info';
    const toast = document.createElement('div');
    toast.className = 'alert ' + kind + ' toast-enter';
    toast.dataset.toastKey = `${kind}:${String(message || '').trim()}`;
    toast.setAttribute('role', kind === 'danger' ? 'alert' : 'status');
    const icon = document.createElement('span');
    icon.className = 'alert-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = kind === 'success' ? '✓' : kind === 'danger' ? '!' : 'i';
    const content = document.createElement('span');
    content.textContent = String(message || '');
    toast.append(icon, content);
    return mountToast(toast, duration || (kind === 'danger' ? 8500 : 5500), options);
  };

  window.sessionControlToast = showToast;
  const flashInUrl = ['message', 'error', 'invitation_flash']
    .some(key => new URL(location.href).searchParams.has(key));
  document.querySelectorAll('[data-transient-toast]').forEach(toast => {
    const icon = toast.querySelector('.alert-icon');
    const message = [...toast.children].find(node => node !== icon)?.textContent?.trim() || toast.textContent.trim();
    toast.dataset.toastKey = `${toast.classList.contains('danger') ? 'danger' : 'success'}:${message}`;
    // A flash in the URL is the result of the action just performed; the same
    // text rendered again without it is a replay and stays hidden.
    mountToast(toast, toast.classList.contains('danger') ? 8500 : 5500, {allowRepeat: flashInUrl});
  });
  const cleanFlashUrl = () => {
    const url = new URL(location.href);
    const hadFlash = ['message', 'error', 'invitation_flash'].some(key => url.searchParams.has(key));
    if (!hadFlash) return;
    url.searchParams.delete('message');
    url.searchParams.delete('error');
    url.searchParams.delete('invitation_flash');
    history.replaceState(history.state, '', `${url.pathname}${url.search}${url.hash}`);
  };
  cleanFlashUrl();
  const initialNodeIds = [...document.querySelectorAll('[data-component-row="server_node"]')]
    .map(row => row.dataset.componentId).sort().join('|');
  const initialAgentIds = [...document.querySelectorAll('[data-component-row="client_agent"]')]
    .map(row => row.dataset.componentId).sort().join('|');
  const initialCompanySources = [...document.querySelectorAll('[data-company-row]')]
    .map(row => `${row.dataset.companyRow}:${row.dataset.companySource || ''}:${row.dataset.companySourceName || ''}:${row.dataset.companySourceHost || ''}`)
    .sort()
    .join('|');

  const setRasState = (ok, hasErrors, updatedAt) => {
    document.querySelectorAll('[data-ras-dot]').forEach(dot => {
      dot.className = `status-dot ${hasErrors ? 'danger' : ok ? 'success' : 'loading'}`;
    });
    document.querySelectorAll('[data-ras-label]').forEach(label => {
      label.textContent = hasErrors
        ? (isControlCenter ? 'Проблемы связи с компонентами' : 'Ошибка RAS')
        : ok
          ? (isControlCenter ? 'Компоненты подключены' : 'RAS подключен')
          : (isControlCenter ? 'Ожидание данных от компонентов' : 'Получение данных');
    });
    document.querySelectorAll('[data-last-updated]').forEach(label => {
      label.textContent = updatedAt ? `Обновлено: ${new Date(updatedAt).toLocaleTimeString('ru-RU')}` : 'Ожидание первого ответа';
    });
  };

  const setBadge = (element, key, label) => {
    if (!element) return;
    element.className = `badge ${key}`;
    element.replaceChildren();
    const dot = document.createElement('span');
    dot.className = `status-dot ${key}`;
    element.append(dot, document.createTextNode(label));
  };

  const paginateTable = table => {
    if (!table) return;
    const rows = [...table.querySelectorAll('tbody tr')];
    const emptyRows = rows.filter(row => row.querySelector('.empty-state'));
    const eligible = rows.filter(row => !emptyRows.includes(row) && row.dataset.filterMatch !== 'false');
    const sizeControl = document.querySelector(`[data-page-size="${CSS.escape(table.id)}"]`);
    const pageSize = Math.max(1, Number(sizeControl?.value || 100000));
    const pageControl = document.querySelector(`[data-page-label="${CSS.escape(table.id)}"]`);
    const pageCount = Math.max(1, Math.ceil(eligible.length / pageSize));
    const currentPage = Math.min(pageCount, Math.max(1, Number(pageControl?.dataset.currentPage || 1)));
    if (pageControl) {
      pageControl.dataset.currentPage = String(currentPage);
      pageControl.textContent = `${currentPage} / ${pageCount}`;
    }
    const start = (currentPage - 1) * pageSize;
    const visible = new Set(eligible.slice(start, start + pageSize));
    rows.forEach(row => {
      row.hidden = emptyRows.includes(row) ? eligible.length > 0 : row.dataset.filterMatch === 'false' || !visible.has(row);
    });
    const visibleCount = document.querySelector(`[data-visible-count][data-table-id="${CSS.escape(table.id)}"]`);
    if (visibleCount) visibleCount.textContent = `${eligible.length} строк`;
    const previous = document.querySelector(`[data-page-prev="${CSS.escape(table.id)}"]`);
    const next = document.querySelector(`[data-page-next="${CSS.escape(table.id)}"]`);
    if (previous) previous.disabled = currentPage <= 1;
    if (next) next.disabled = currentPage >= pageCount;
  };

  const sortTableRows = table => {
    if (!table || table.dataset.sortColumn === undefined) return;
    const index = Number(table.dataset.sortColumn);
    const direction = table.dataset.sortDirection || 'asc';
    const body = table.tBodies[0];
    if (!body || !Number.isInteger(index)) return;
    const rows = [...body.rows];
    rows.sort((left, right) => {
      const a = (left.cells[index]?.textContent || '').trim();
      const b = (right.cells[index]?.textContent || '').trim();
      const aNumber = Number(a.replace(/[^0-9.-]/g, ''));
      const bNumber = Number(b.replace(/[^0-9.-]/g, ''));
      const numeric = a && b && Number.isFinite(aNumber) && Number.isFinite(bNumber);
      const comparison = numeric ? aNumber - bNumber : a.localeCompare(b, 'ru', {numeric: true, sensitivity: 'base'});
      return direction === 'asc' ? comparison : -comparison;
    });
    rows.forEach(row => body.appendChild(row));
  };

  const filterTable = (table, {resetPage = true} = {}) => {
    if (!table) return;
    const search = document.querySelector(`[data-table-search="${CSS.escape(table.id)}"]`);
    const query = search ? search.value.trim().toLocaleLowerCase() : '';
    const filters = [...document.querySelectorAll('[data-table-filter]')]
      .filter(control => !control.dataset.tableId || control.dataset.tableId === table.id);
    table.querySelectorAll('tbody tr').forEach(row => {
      const matchesSearch = !query || (row.dataset.searchText || row.textContent.toLocaleLowerCase()).includes(query);
      const matchesFilters = filters.every(control => {
        const value = control.value.toLocaleLowerCase();
        const key = control.dataset.tableFilter.replace(/-([a-z])/g, (_match, letter) => letter.toUpperCase());
        return !value || (row.dataset[key] || '') === value;
      });
      row.dataset.filterMatch = String(matchesSearch && matchesFilters);
    });
    if (table.id === 'base-picker') {
      const emptyRow = table.querySelector('[data-base-picker-empty]');
      const emptyMessage = emptyRow?.querySelector('[data-base-picker-empty-message]');
      const dataRows = [...table.querySelectorAll('tbody tr[data-base-picker-row]')];
      const hasMatch = dataRows.some(row => row.dataset.filterMatch !== 'false');
      if (emptyMessage && dataRows.length && !hasMatch) emptyMessage.textContent = 'По заданным условиям базы не найдены.';
      else if (emptyMessage && dataRows.length && hasMatch) emptyMessage.textContent = '';
    }
    const pageControl = document.querySelector(`[data-page-label="${CSS.escape(table.id)}"]`);
    if (pageControl && resetPage) pageControl.dataset.currentPage = '1';
    paginateTable(table);
  };

  document.querySelectorAll('[data-table-search]').forEach(input => {
    input.addEventListener('input', () => filterTable(document.getElementById(input.dataset.tableSearch)));
  });
  document.querySelectorAll('[data-table-filter]').forEach(select => {
    select.addEventListener('change', () => {
      const id = select.dataset.tableId;
      const table = id ? document.getElementById(id) : document.querySelector('.admin-table');
      filterTable(table);
    });
  });
  document.querySelectorAll('[data-page-size]').forEach(select => {
    select.addEventListener('change', () => filterTable(document.getElementById(select.dataset.pageSize)));
  });
  document.querySelectorAll('[data-page-prev], [data-page-next]').forEach(button => {
    button.addEventListener('click', () => {
      const id = button.dataset.pagePrev || button.dataset.pageNext;
      const table = document.getElementById(id);
      const label = document.querySelector(`[data-page-label="${CSS.escape(id)}"]`);
      if (!table || !label) return;
      const direction = button.dataset.pagePrev ? -1 : 1;
      label.dataset.currentPage = String(Math.max(1, Number(label.dataset.currentPage || 1) + direction));
      paginateTable(table);
    });
  });
  document.querySelectorAll('[data-reset-filters]').forEach(button => {
    button.addEventListener('click', () => {
      const id = button.dataset.resetFilters;
      document.querySelectorAll(`[data-table-search="${CSS.escape(id)}"]`).forEach(input => { input.value = ''; });
      document.querySelectorAll(`[data-table-filter][data-table-id="${CSS.escape(id)}"]`).forEach(select => { select.value = ''; });
      const label = document.querySelector(`[data-page-label="${CSS.escape(id)}"]`);
      if (label) label.dataset.currentPage = '1';
      filterTable(document.getElementById(id));
    });
  });
  document.querySelectorAll('.admin-table th').forEach((header, index) => {
    const table = header.closest('table');
    if (!table?.id || !header.textContent.trim()) return;
    header.tabIndex = 0;
    header.setAttribute('role', 'button');
    header.setAttribute('aria-label', `${header.textContent.trim()}, сортировать`);
    const sort = () => {
      const direction = table.dataset.sortColumn === String(index) && table.dataset.sortDirection === 'asc' ? 'desc' : 'asc';
      table.dataset.sortColumn = String(index);
      table.dataset.sortDirection = direction;
      sortTableRows(table);
      filterTable(table);
    };
    header.addEventListener('click', sort);
    header.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); sort(); }
    });
  });
  document.querySelectorAll('.admin-table').forEach(table => filterTable(table));

  document.querySelectorAll('tr[data-row-href]').forEach(row => {
    const openRow = event => {
      if (event.target.closest('a, button, input, select, textarea')) return;
      window.location.href = row.dataset.rowHref;
    };
    row.addEventListener('click', openRow);
    row.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openRow(event);
      }
    });
  });

  const syncDialogScrollLock = () => {
    const open = Boolean(document.querySelector('dialog[open]'));
    body.classList.toggle('dialog-open', open);
    document.documentElement.classList.toggle('dialog-open', open);
  };
  const basePicker = document.getElementById('base-picker');
  const updateBasePicker = bases => {
    if (!basePicker?.tBodies[0]) return 0;
    const bodyRows = basePicker.tBodies[0];
    const emptyRow = bodyRows.querySelector('[data-base-picker-empty]') || document.createElement('tr');
    const previousSelection = new Map([...bodyRows.querySelectorAll('input[name="base"]')]
      .map(input => [input.value, input.checked]));
    const staleAssignedRows = [...bodyRows.querySelectorAll('tr[data-base-stale="true"]')];
    const companyId = String(body.dataset.companyId || '');
    const companyName = String(body.dataset.companyName || '');
    const localOnly = body.dataset.basePickerLocalOnly === 'true';
    const sourceNodeId = String(body.dataset.companySourceNode || '');
    const keys = new Set();
    const rows = [];

    const addCell = (row, value, className = '') => {
      const cell = document.createElement('td');
      if (className) cell.className = className;
      cell.textContent = value || '—';
      row.appendChild(cell);
      return cell;
    };
    const statusFor = (base, assignable, assignedHere) => {
      const state = String(base.source_status || '').toUpperCase();
      if (assignable) return ['success', 'Доступна'];
      if (assignedHere) return ['neutral', 'Уже назначена; можно снять привязку'];
      if (state === 'DISABLED') return ['warning', 'Узел отключён в Control Center'];
      if (state === 'DEGRADED' || state === 'ERROR') return ['warning', 'Нет свежих данных'];
      return ['neutral', 'Источник офлайн'];
    };

    (Array.isArray(bases) ? bases : []).forEach(base => {
      if (!base || !base.key) return;
      if (localOnly && !(base.source_type === 'server_node' && String(base.source_id || '') === sourceNodeId)) return;
      const key = String(base.key);
      keys.add(key);
      const row = document.createElement('tr');
      const sourceType = String(base.source_type || 'server_node');
      const name = String(base.infobase_name || base.base_id || base.infobase_id || 'База');
      const sourceName = String(base.server_name || base.node_name || base.source_id || '—');
      const basePath = String(base.base_path || '');
      const companyIdMatches = Boolean(companyId) && base.company_id !== undefined && base.company_id !== null
        && String(base.company_id) === companyId;
      const assignedHere = companyIdMatches || (
        (base.company_id === undefined || base.company_id === null)
        && Boolean(base.company_name) && String(base.company_name) === companyName
      );
      const assignedElsewhere = Boolean(base.company_name) && !assignedHere;
      const assignable = base.assignable === undefined ? Boolean(base.online) : Boolean(base.assignable);
      const wasSelected = previousSelection.has(key) ? previousSelection.get(key) : assignedHere;
      const checked = !assignedElsewhere && Boolean(wasSelected);
      const stale = !assignable;
      row.dataset.basePickerRow = 'true';
      row.dataset.baseKey = key;
      row.dataset.searchText = `${name} ${sourceName} ${base.company_name || ''} ${basePath}`.toLocaleLowerCase();
      row.dataset.sourceType = sourceType;
      row.dataset.assignment = base.company_name ? 'assigned' : 'unassigned';
      if (stale) row.dataset.baseStale = 'true';
      if (assignedElsewhere || (stale && !assignedHere)) row.classList.add('disabled-row');

      const checkboxCell = document.createElement('td');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.name = 'base';
      checkbox.value = key;
      checkbox.checked = checked;
      checkbox.disabled = assignedElsewhere || (stale && !assignedHere);
      checkboxCell.appendChild(checkbox);
      row.appendChild(checkboxCell);

      const nameCell = document.createElement('td');
      const nameLabel = document.createElement('strong');
      nameLabel.title = name;
      nameLabel.textContent = name;
      nameCell.appendChild(nameLabel);
      if (basePath) {
        const pathLabel = document.createElement('small');
        pathLabel.className = 'muted block';
        pathLabel.textContent = basePath;
        nameCell.appendChild(pathLabel);
      }
      row.appendChild(nameCell);
      addCell(row, sourceType === 'client_agent' ? 'Файловая' : 'Серверная');
      addCell(row, sourceType === 'client_agent' ? 'Client Agent' : 'Server Node');
      addCell(row, sourceName);

      const companyCell = document.createElement('td');
      if (assignedHere) {
        const badge = document.createElement('span');
        badge.className = 'badge info';
        badge.textContent = 'Текущая компания';
        companyCell.appendChild(badge);
      } else if (assignedElsewhere) companyCell.textContent = String(base.company_name);
      else {
        const unassigned = document.createElement('span');
        unassigned.className = 'muted';
        unassigned.textContent = 'Не назначена';
        companyCell.appendChild(unassigned);
      }
      row.appendChild(companyCell);

      const availabilityCell = document.createElement('td');
      const [statusClass, statusText] = statusFor(base, assignable, assignedHere);
      const statusBadge = document.createElement('span');
      statusBadge.className = `badge ${statusClass}`;
      statusBadge.textContent = statusText;
      availabilityCell.appendChild(statusBadge);
      row.appendChild(availabilityCell);
      rows.push(row);
    });

    staleAssignedRows.forEach(row => {
      const key = row.dataset.baseKey || row.querySelector('input[name="base"]')?.value || '';
      if (key && !keys.has(key)) {
        keys.add(key);
        rows.push(row);
      }
    });

    emptyRow.dataset.basePickerEmpty = 'true';
    emptyRow.hidden = rows.length > 0;
    bodyRows.replaceChildren(...rows, emptyRow);
    const emptyMessage = emptyRow.querySelector('[data-base-picker-empty-message]');
    if (emptyMessage) emptyMessage.textContent = localOnly
      ? 'Этот Server Node ещё не передал список баз.'
      : 'Server Node и Client Agent ещё не передали список баз.';
    filterTable(basePicker);
    return rows.length;
  };

  let basePickerRequest = null;
  const refreshBasePicker = async () => {
    if (!basePicker || basePickerRequest) return basePickerRequest;
    const dialog = basePicker.closest('dialog');
    const status = dialog?.querySelector('[data-base-picker-status]');
    const submit = dialog?.querySelector('button[type="submit"]');
    if (status) {
      status.hidden = false;
      status.classList.remove('error');
      status.textContent = 'Обновляем список баз…';
    }
    if (submit) submit.disabled = true;
    basePickerRequest = (async () => {
      try {
        const response = await fetch('/api/dashboard', {cache: 'no-store'});
        if (response.status === 401) { location.reload(); return; }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        updateBasePicker(data.available_bases || []);
        if (status) {
          status.hidden = true;
          status.textContent = '';
        }
      } catch (_error) {
        if (status) {
          status.hidden = false;
          status.classList.add('error');
          status.textContent = 'Не удалось обновить список. Показаны данные, полученные при открытии страницы.';
        }
        if (!basePicker.tBodies[0].querySelector('tr[data-base-picker-row]')) {
          const empty = basePicker.tBodies[0].querySelector('[data-base-picker-empty]');
          if (empty) empty.hidden = false;
          const message = empty?.querySelector('[data-base-picker-empty-message]');
          if (message) message.textContent = 'Не удалось получить список баз. Повторите открытие окна.';
        }
      } finally {
        basePickerRequest = null;
        if (submit) submit.disabled = false;
      }
    })();
    return basePickerRequest;
  };

  const openDialog = dialog => {
    if (!dialog || dialog.open) return;
    dialog.showModal();
    syncDialogScrollLock();
    if (dialog.id === 'assign-bases') refreshBasePicker();
  };

  window.sessionControlOpenDialog = openDialog;

  const controlModeDescriptions = {
    monitor: 'Показывает использование лимита. Автоматическое завершение сеансов выключено.',
    warn: 'При достижении лимита система показывает предупреждение. Автоматическое завершение сеансов выключено.',
    enforce: isControlCenter ? 'При превышении лимита Control Center передаёт ограничение назначенным Server Node и Client Agent для завершения лишних сеансов.' : 'При превышении лимита Server Node завершает лишние сеансы в базах этой компании на своём сервере.',
  };
  document.querySelectorAll('[data-control-mode-select]').forEach(select => {
    const hint = select.closest('.field-with-hint')?.querySelector('[data-control-mode-help]');
    if (!hint) return;
    const updateHint = () => {
      hint.textContent = controlModeDescriptions[select.value] || controlModeDescriptions.monitor;
    };
    select.addEventListener('change', updateHint);
    updateHint();
  });

  const offlinePolicyDescriptions = {
    last_policy: 'При потере связи продолжает действовать последняя полученная политика.',
    reserve: 'Ограничение действует в течение срока резерва после потери связи.',
    deny_new: 'При потере связи завершаются только новые сеансы.',
    monitor: 'При потере связи сеансы автоматически не завершаются.',
  };
  document.querySelectorAll('[data-offline-policy-select]').forEach(select => {
    const hint = select.closest('.field-with-hint')?.querySelector('[data-offline-policy-help]');
    if (!hint) return;
    const updateHint = () => {
      hint.textContent = offlinePolicyDescriptions[select.value] || offlinePolicyDescriptions.last_policy;
    };
    select.addEventListener('change', updateHint);
    updateHint();
  });

  const copyText = async value => {
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(value);
        return true;
      } catch (_error) {
        // Fall through to the local selection-based copy path.
      }
    }
    const activeElement = document.activeElement;
    const field = document.createElement('textarea');
    field.value = value;
    field.setAttribute('readonly', '');
    field.style.position = 'fixed';
    field.style.left = '-10000px';
    field.style.top = '0';
    document.body.appendChild(field);
    field.select();
    field.setSelectionRange(0, value.length);
    let copied = false;
    try {
      copied = document.execCommand('copy');
    } catch (_error) {
      copied = false;
    }
    field.remove();
    if (activeElement instanceof HTMLElement) activeElement.focus({preventScroll: true});
    return copied;
  };

  document.querySelectorAll('[data-copy-text]').forEach(button => {
    button.addEventListener('click', async () => {
      const copied = await copyText(button.dataset.copyText || '');
      showToast(
        copied ? 'Код скопирован в буфер обмена.' : 'Не удалось скопировать код. Выделите его и скопируйте вручную.',
        copied ? 'success' : 'danger',
        null,
        {allowRepeat: true},
      );
    });
  });
  document.querySelectorAll('[data-open-dialog]').forEach(button => {
    button.addEventListener('click', () => openDialog(document.getElementById(button.dataset.openDialog)));
  });
  document.querySelectorAll('[data-close-dialog]').forEach(button => {
    button.addEventListener('click', () => button.closest('dialog')?.close());
  });
  document.querySelectorAll('dialog').forEach(dialog => {
    dialog.addEventListener('click', event => {
      if (event.target === dialog) dialog.close();
    });
  });

  document.querySelectorAll('[data-node-base-picker]').forEach(picker => {
    const form = picker.closest('form');
    const selector = form?.querySelector('[data-node-selector]');
    const hint = picker.querySelector('[data-node-base-hint]');
    const rows = [...picker.querySelectorAll('[data-node-id]')];
    if (!selector) return;
    const applyNodeFilter = () => {
      const nodeId = selector.value;
      let available = 0;
      let assigned = 0;
      rows.forEach(row => {
        const matches = Boolean(nodeId) && row.dataset.nodeId === nodeId;
        row.hidden = !matches;
        const checkbox = row.querySelector('input[type="checkbox"]');
        const isAssigned = row.dataset.assigned === 'true';
        if (checkbox) {
          checkbox.disabled = !matches || isAssigned;
          if (!matches || isAssigned) checkbox.checked = false;
        }
        if (matches && isAssigned) assigned += 1;
        else if (matches) available += 1;
      });
      if (hint) hint.textContent = !nodeId
        ? 'Выберите Server Node, чтобы увидеть его базы.'
        : available
          ? `Свободных баз: ${available}${assigned ? ` · уже назначено: ${assigned}` : ''}. Выберите одну или несколько.`
          : assigned
            ? `Все базы этого Server Node уже назначены компаниям: ${assigned}.`
            : 'Этот Server Node ещё не передал список баз.';
    };
    selector.addEventListener('change', applyNodeFilter);
    applyNodeFilter();
  });

  const serverList = document.querySelector('[data-server-list]');
  const updateServerRemoveButtons = () => {
    if (!serverList) return;
    const rows = serverList.querySelectorAll('[data-server-row]');
    rows.forEach(row => {
      row.querySelector('[data-remove-server]').disabled = rows.length <= 1;
    });
  };
  document.querySelector('[data-add-server]')?.addEventListener('click', () => {
    const template = document.getElementById('server-row-template');
    if (!serverList || !template) return;
    const row = template.content.firstElementChild.cloneNode(true);
    serverList.appendChild(row);
    updateServerRemoveButtons();
    row.querySelector('input')?.focus();
  });
  serverList?.addEventListener('click', event => {
    const button = event.target.closest('[data-remove-server]');
    if (!button || button.disabled) return;
    button.closest('[data-server-row]')?.remove();
    updateServerRemoveButtons();
  });
  updateServerRemoveButtons();

  document.querySelector('[data-sidebar-toggle]')?.addEventListener('click', () => body.classList.toggle('sidebar-open'));
  document.querySelector('[data-sidebar-backdrop]')?.addEventListener('click', () => body.classList.remove('sidebar-open'));

  const updateCompanyRows = companies => {
    for (const company of companies) {
      const scopes = document.querySelectorAll(`[data-company-row="${company.id}"], body[data-company-id="${company.id}"]`);
      scopes.forEach(scope => {
        scope.querySelectorAll('[data-company-users]').forEach(node => node.textContent = company.user_session_count);
        scope.querySelectorAll('[data-company-limit]').forEach(node => node.textContent = company.session_limit > 0 ? company.session_limit : '∞');
        scope.querySelectorAll('[data-company-mode-label]').forEach(node => node.textContent = company.mode_label || company.mode || '—');
        scope.querySelectorAll('[data-company-server-nodes]').forEach(node => node.textContent = company.server_node_count);
        scope.querySelectorAll('[data-company-client-agents]').forEach(node => node.textContent = company.client_agent_count);
        scope.querySelectorAll('[data-company-remaining]').forEach(node => node.textContent = company.remaining_sessions ?? '—');
        scope.querySelectorAll('[data-company-ignored]').forEach(node => node.textContent = company.ignored_session_count);
        scope.querySelectorAll('[data-company-usage-text]').forEach(node => node.textContent = `${company.user_session_count} / ${company.session_limit || '∞'}`);
        scope.querySelectorAll('[data-company-progress]').forEach(progress => {
          progress.max = company.session_limit || 1;
          progress.value = company.user_session_count;
          progress.className = progress.classList.contains('limit-progress') ? `limit-progress ${company.status_key}` : company.status_key;
        });
        scope.querySelectorAll('[data-company-status]').forEach(node => setBadge(node, company.status_key, company.status_label));
        const status = scope.querySelector('[data-control-status]');
        if (status) status.textContent = company.control_status?.error || company.control_status?.message || '';
      });
    }
  };

  const addTextCell = (row, value, className = '') => {
    const cell = document.createElement('td');
    if (className) cell.className = className;
    cell.textContent = value || '—';
    row.appendChild(cell);
    return cell;
  };

  const formatDuration = startedAt => {
    if (!startedAt) return '—';
    const started = new Date(startedAt);
    if (Number.isNaN(started.getTime())) return '—';
    const totalSeconds = Math.max(0, Math.floor((Date.now() - started.getTime()) / 1000));
    const days = Math.floor(totalSeconds / 86400);
    const hours = Math.floor((totalSeconds % 86400) / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    const clock = [hours, minutes, seconds].map(value => String(value).padStart(2, '0')).join(':');
    return days ? `${days} дн. ${clock}` : clock;
  };

  const formatTimestamp = value => {
    if (!value) return '—';
    const timestamp = new Date(value);
    if (Number.isNaN(timestamp.getTime())) return value;
    return timestamp.toLocaleString('ru-RU', {
      day: '2-digit', month: '2-digit', year: 'numeric',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
    }).replace(',', '');
  };

  const updateDurations = () => {
    document.querySelectorAll('[data-session-duration]').forEach(node => {
      node.textContent = formatDuration(node.dataset.sessionDuration);
    });
  };

  const updateTimestamps = () => {
    document.querySelectorAll('[data-timestamp]').forEach(node => {
      node.textContent = formatTimestamp(node.dataset.timestamp);
    });
  };

  const renderCompanySessions = companies => {
    const companyId = body.dataset.companyId || '';
    const target = document.querySelector('[data-company-session-body]');
    if (!companyId || !target) return;
    const company = companies.find(item => String(item.id) === String(companyId));
    if (!company) return;
    target.replaceChildren();
    if (!company.sessions.length) {
      const row = document.createElement('tr');
      const cell = document.createElement('td'); cell.colSpan = 7;
      const empty = document.createElement('div'); empty.className = 'empty-state compact';
      const title = document.createElement('strong'); title.textContent = 'Активных пользовательских сеансов нет';
      const hint = document.createElement('span'); hint.textContent = 'Новые подключения появятся автоматически.';
      empty.append(title, hint); cell.appendChild(empty); row.appendChild(cell); target.appendChild(row); return;
    }
    for (const session of company.sessions) {
      const row = document.createElement('tr');
      row.dataset.searchText = `${session.user_name || ''} ${session.infobase_name || ''}`.toLocaleLowerCase();
      const user = addTextCell(row, session.user_name); user.innerHTML = '';
      const strong = document.createElement('strong'); strong.textContent = session.user_name || '—'; user.appendChild(strong);
      addTextCell(row, session.infobase_name || session.infobase_id);
      addTextCell(row, session.source_name || session.source_id);
      addTextCell(row, session.host);
      const app = addTextCell(row, ''); app.textContent = '';
      const tag = document.createElement('span'); tag.className = 'code-badge'; tag.textContent = session.app_name || 'Не указан'; tag.title = session.app_id || ''; app.appendChild(tag);
      addTextCell(row, formatTimestamp(session.started_at));
      const id = addTextCell(row, ''); id.textContent = '';
      const code = document.createElement('code'); code.textContent = session.id || '—'; id.appendChild(code);
      target.appendChild(row);
    }
    const table = document.getElementById('company-sessions');
    sortTableRows(table);
    filterTable(table, {resetPage: false});
  };

  const renderAllSessions = sessions => {
    const target = document.querySelector('[data-all-sessions-body]');
    if (!target) return;
    const table = target.closest('table');
    target.replaceChildren();
    document.querySelectorAll('dialog[id^="session-details-"], dialog[id^="terminate-session-"], dialog[data-session-rendered]')
      .forEach(dialog => { if (!dialog.open) dialog.remove(); });
    if (!sessions.length) {
      const row = document.createElement('tr'); const cell = document.createElement('td'); cell.colSpan = 11;
      const empty = document.createElement('div'); empty.className = 'empty-state';
      const title = document.createElement('strong'); title.textContent = 'Активных сеансов нет';
      empty.appendChild(title); cell.appendChild(empty); row.appendChild(cell); target.appendChild(row);
      const total = document.querySelector('[data-session-total]'); if (total) total.textContent = '0';
      const counted = document.querySelector('[data-session-counted]'); if (counted) counted.textContent = '0';
      filterTable(table, {resetPage: false});
      return;
    }
    const appRole = body.dataset.appRole || '';
    const canTerminate = appRole === 'control_center' || appRole === 'server_node';
    const createDialog = (id, title, subtitle, entries, sessionKey, formAction = '') => {
      const existing = document.getElementById(id);
      if (existing?.open) return existing;
      existing?.remove();
      const dialog = document.createElement('dialog');
      dialog.id = id;
      dialog.className = 'modal small session-rendered-dialog';
      dialog.dataset.sessionRendered = 'true';
      dialog.dataset.sessionKey = sessionKey;
      dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
      const container = formAction ? document.createElement('form') : document.createElement('div');
      if (formAction) { container.action = formAction; container.method = 'post'; }
      const header = document.createElement('div'); header.className = 'modal-header';
      const heading = document.createElement('div');
      const h2 = document.createElement('h2'); h2.textContent = title;
      const caption = document.createElement('p'); caption.textContent = subtitle || '';
      heading.append(h2, caption);
      const closeTop = document.createElement('button'); closeTop.type = 'button'; closeTop.className = 'icon-button'; closeTop.textContent = '×';
      closeTop.setAttribute('aria-label', 'Закрыть'); closeTop.addEventListener('click', () => dialog.close());
      header.append(heading, closeTop);
      const content = document.createElement('div'); content.className = 'modal-body';
      const list = document.createElement('dl'); list.className = 'detail-list';
      for (const [label, value] of entries) {
        const term = document.createElement('dt'); term.textContent = label;
        const detail = document.createElement('dd'); detail.textContent = value || '—';
        list.append(term, detail);
      }
      content.appendChild(list);
      if (formAction) {
        const reasonLabel = document.createElement('label'); reasonLabel.className = 'field';
        const reasonTitle = document.createElement('span'); reasonTitle.textContent = 'Причина *';
        const reason = document.createElement('textarea'); reason.name = 'reason'; reason.maxLength = 500; reason.required = true; reason.rows = 3;
        reason.placeholder = 'Укажите причину завершения';
        reasonLabel.append(reasonTitle, reason);
        content.appendChild(reasonLabel);
      }
      const footer = document.createElement('div'); footer.className = 'modal-footer';
      const cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'button secondary'; cancel.textContent = 'Отмена';
      cancel.addEventListener('click', () => dialog.close());
      footer.appendChild(cancel);
      if (formAction) {
        const submit = document.createElement('button'); submit.type = 'submit'; submit.className = 'button danger'; submit.textContent = 'Завершить сеанс';
        footer.appendChild(submit);
      }
      container.append(header, content, footer);
      dialog.appendChild(container);
      document.body.appendChild(dialog);
      return dialog;
    };
    sessions.forEach(session => {
      const sessionKey = JSON.stringify([
        session.source_type || '', session.target_id || '',
        session.base_id || session.infobase_id || '', session.session_id || session.id || '',
      ]);
      const dialogSuffix = encodeURIComponent(sessionKey);
      const row = document.createElement('tr');
      if (!session.counted) row.className = 'technical-row';
      const clientIp = session.client_ip || session.ip || session.connection_address || '';
      row.dataset.searchText = `${session.user_name || ''} ${session.host || ''} ${session.infobase_name || ''} ${clientIp} ${session.app_name || ''}`.toLocaleLowerCase();
      row.dataset.company = (session.company_name || '').toLocaleLowerCase();
      row.dataset.source = session.source_type || '';
      row.dataset.base = (session.infobase_name || '').toLocaleLowerCase();
      row.dataset.kind = session.counted ? 'counted' : 'ignored';
      row.dataset.status = session.source_status === 'ONLINE' ? 'online' : 'offline';
      addTextCell(row, session.company_name);
      const sourceCell = addTextCell(row, ''); sourceCell.textContent = '';
      const sourceBadge = document.createElement('span'); sourceBadge.className = `badge ${session.source_type === 'server_node' ? 'info' : 'neutral'}`;
      sourceBadge.textContent = session.source_type === 'server_node' ? 'Server Node' : 'Client Agent';
      const sourceName = document.createElement('small'); sourceName.className = 'muted block'; sourceName.textContent = session.source_name || session.target_id || '';
      sourceCell.append(sourceBadge, sourceName);
      addTextCell(row, session.infobase_name);
      const user = addTextCell(row, ''); user.textContent = ''; const strong = document.createElement('strong'); strong.textContent = session.user_name || '—'; user.appendChild(strong);
      addTextCell(row, session.host);
      addTextCell(row, clientIp);
      const app = addTextCell(row, ''); app.textContent = ''; const tag = document.createElement('span');
      const appType = (session.app_id || '').toLocaleLowerCase();
      tag.className = `code-badge ${appType === 'backgroundjob' ? 'background-job' : appType === 'designer' ? 'designer' : ''}`;
      tag.textContent = session.app_name || 'Не указан'; tag.title = session.app_id || ''; app.appendChild(tag);
      addTextCell(row, formatTimestamp(session.started_at));
      const duration = addTextCell(row, ''); duration.textContent = ''; const durationText = document.createElement('span');
      durationText.dataset.sessionDuration = session.started_at || ''; durationText.textContent = formatDuration(session.started_at); duration.appendChild(durationText);
      const counted = addTextCell(row, ''); counted.textContent = ''; const badge = document.createElement('span'); setBadge(badge, session.counted ? 'success' : 'neutral', session.counted ? 'Учитывается' : 'Не учитывается'); counted.appendChild(badge);
      const actions = addTextCell(row, ''); actions.className = 'actions-cell';
      const detailId = `session-details-live-${dialogSuffix}`;
      const detailButton = document.createElement('button'); detailButton.type = 'button'; detailButton.className = 'button secondary compact'; detailButton.textContent = 'Подробнее';
      detailButton.addEventListener('click', () => openDialog(document.getElementById(detailId)));
      actions.appendChild(detailButton);
      const entries = [
        ['Компания', session.company_name || 'Не назначена'],
        ['Источник', session.source_name || session.target_id || '—'],
        ['База', session.infobase_name || session.infobase_id || '—'],
        ['Пользователь', session.user_name || '—'],
        ['Компьютер', session.host || '—'],
        ['IP', clientIp || '—'],
        ['Приложение', session.app_name || '—'],
        ['Начало', formatTimestamp(session.started_at)],
        ['ID сеанса', session.session_id || session.id || '—'],
      ];
      createDialog(detailId, 'Сеанс 1С', session.infobase_name || '', entries, sessionKey);
      if (canTerminate && session.counted) {
        const terminateId = `terminate-session-live-${dialogSuffix}`;
        const terminateButton = document.createElement('button'); terminateButton.type = 'button'; terminateButton.className = 'button danger compact'; terminateButton.textContent = 'Завершить';
        terminateButton.addEventListener('click', () => openDialog(document.getElementById(terminateId)));
        actions.appendChild(terminateButton);
        const route = appRole === 'control_center'
          ? '/sessions/terminate'
          : `/sessions/${encodeURIComponent(session.id || session.session_id)}/terminate`;
        const dialog = createDialog(terminateId, 'Завершить сеанс?', `Источник: ${session.source_name || session.target_id || '—'}`, entries, sessionKey, route);
        if (appRole === 'control_center') {
          const form = dialog.querySelector('form');
          const values = {
            source_type: session.source_type || '',
            target_id: session.target_id || '',
            session_id: session.session_id || session.id || '',
            base_id: session.base_id || session.infobase_id || '',
            cluster_id: session.cluster_id || '',
          };
          Object.entries(values).forEach(([name, value]) => {
            const input = document.createElement('input'); input.type = 'hidden'; input.name = name; input.value = value; form.prepend(input);
          });
        }
      }
      target.appendChild(row);
    });
    const total = document.querySelector('[data-session-total]'); if (total) total.textContent = sessions.length;
    const counted = document.querySelector('[data-session-counted]');
    if (counted) counted.textContent = sessions.filter(item => item.counted).length;
    sortTableRows(table);
    filterTable(table, {resetPage: false});
  };

  const componentStatusKey = component => {
    const state = String(component.state || '').toUpperCase();
    if (['ERROR', 'DEGRADED'].includes(state)) return 'danger';
    if (state === 'OFFLINE') return 'warning';
    return component.online ? 'success' : 'neutral';
  };

  const componentSignature = (kind, component) => {
    const common = [component.state || '', Boolean(component.online), component.last_error || ''];
    if (kind === 'client_agent') {
      return JSON.stringify([
        ...common,
        (component.bases || []).map(base => [base.base_id || '', base.name || '', base.path || '', Boolean(base.available)]),
        (component.sessions || []).map(session => [
          session.session_id || '', session.base_id || '', session.user_name || '',
          session.application || '', session.started_at || '',
        ]),
      ]);
    }
    const snapshot = component.snapshot || {};
    const servers = Array.isArray(snapshot.servers) ? snapshot.servers : [];
    return JSON.stringify([
      ...common,
      servers.map(server => [
        server.endpoint || '',
        (server.clusters || []).map(item => {
          const cluster = item.cluster || {};
          return [
            cluster.id || '', cluster.name || '',
            (item.infobases || []).map(base => [base.id || '', base.name || '', base.db_name || '']),
            (item.sessions || []).map(session => [
              session.id || '', session.infobase_id || '', session.user_name || '',
              session.host || '', session.app_id || '', session.started_at || '',
            ]),
          ];
        }),
      ]),
    ]);
  };

  const formIsDirty = form => {
    const dialog = form.closest('dialog');
    if (dialog && !dialog.open) return false;
    if (form.dataset.submitting === 'true') return true;
    return [...form.elements].some(control => {
      if (!control.matches('input, select, textarea') || control.type === 'hidden' || control.disabled) return false;
      if (control.type === 'checkbox' || control.type === 'radio') return control.checked !== control.defaultChecked;
      if (control instanceof HTMLSelectElement) {
        return [...control.options].some(option => option.selected !== option.defaultSelected);
      }
      return control.value !== control.defaultValue;
    });
  };

  const userIsWorking = () => {
    if (document.querySelector('dialog[open]')) return true;
    const active = document.activeElement;
    const activeDialog = active?.closest('dialog');
    if (active?.matches('input, select, textarea, [contenteditable="true"]') && active.closest('form') && (!activeDialog || activeDialog.open)) return true;
    return [...document.querySelectorAll('form')].some(formIsDirty);
  };

  const syncCompanyControlForm = company => {
    const form = document.querySelector('#settings .settings-form');
    if (!form) return false;
    const values = {
      session_limit: company.session_limit,
      mode: company.mode,
      offline_policy: company.offline_policy,
      reservation_seconds: company.reservation_seconds,
      excluded_users: Array.isArray(company.excluded_users) ? company.excluded_users.join('\n') : company.excluded_users,
    };
    Object.entries(values).forEach(([name, value]) => {
      if (value === undefined || value === null) return;
      const control = form.elements.namedItem(name);
      if (!(control instanceof HTMLElement) || !('value' in control)) return;
      const unchanged = control instanceof HTMLSelectElement
        ? [...control.options].every(option => option.selected === option.defaultSelected)
        : control.value === control.defaultValue;
      if (!unchanged) return;
      const next = String(value);
      control.value = next;
      control.defaultValue = next;
      if (control instanceof HTMLSelectElement) {
        [...control.options].forEach(option => { option.defaultSelected = option.value === next; });
      }
      control.dispatchEvent(new Event('change', {bubbles: true}));
    });
    return true;
  };

  const syncCompanySummary = company => {
    const limit = Number(company.session_limit || 0);
    const users = Number(company.user_session_count || 0);
    const userCount = document.querySelector('[data-company-users]');
    const limitValue = document.querySelector('[data-company-limit]');
    const progress = document.querySelector('[data-company-progress]');
    const remaining = document.querySelector('[data-company-remaining]');
    const ignored = document.querySelector('[data-company-ignored]');
    const mode = document.querySelector('[data-company-mode-label]');
    const overLimit = document.querySelector('[data-company-over-limit]');
    if (userCount) userCount.textContent = String(users);
    if (limitValue) limitValue.textContent = limit > 0 ? String(limit) : '∞';
    if (progress) {
      progress.max = limit > 0 ? limit : 1;
      progress.value = users;
      progress.className = `limit-progress ${company.status_key || 'success'}`;
    }
    if (remaining) remaining.textContent = company.remaining_sessions ?? 'без ограничения';
    if (ignored && company.ignored_session_count !== undefined) ignored.textContent = String(company.ignored_session_count);
    if (mode && company.mode_label) mode.textContent = company.mode_label;
    if (overLimit) overLimit.hidden = !Boolean(company.over_limit);
    document.querySelectorAll('[data-company-status]').forEach(status => {
      setBadge(status, company.status_key || 'neutral', company.status_label || 'Норма');
    });
  };

  const commandStatusLabels = {
    pending: 'Ожидает', delivered: 'Доставлена', completed: 'Выполнена', failed: 'Ошибка',
  };
  const commandStatusClass = status =>
    status === 'completed' ? 'success' : status === 'failed' ? 'danger' : status === 'delivered' ? 'info' : 'neutral';
  const nodeStateNeedsWarning = node => {
    const state = String(node.state || node.node_state || '').toUpperCase();
    return ['OFFLINE', 'ERROR', 'DEGRADED', 'DISABLED', 'DETACHED'].includes(state) || node.online === false;
  };
  const updateCommandRow = command => {
    const commandList = pendingCommandWatch?.target ? document.querySelector(`[data-node-command-list="${CSS.escape(String(pendingCommandWatch.target))}"]`) : document;
    const row = commandList?.querySelector(`[data-node-command-id="${CSS.escape(String(command.id))}"]`);
    if (!row) return null;
    row.dataset.commandStatus = String(command.status || 'pending');
    const status = row.querySelector('[data-command-status-label]');
    if (status) {
      setBadge(
        status,
        command.status_class || commandStatusClass(command.status),
        command.status_label || commandStatusLabels[command.status] || command.status || 'Ожидает',
      );
    }
    const result = row.querySelector('[data-command-result]');
    if (result && (command.result_display !== undefined || command.result !== undefined)) {
      result.textContent = command.result_display || command.result || '—';
    }
    return row;
  };
  const companyCommandId = body.dataset.pendingCommandId || '';
  const nodeCommandId = body.dataset.nodeCommandWatch || (document.querySelector('[data-node-command-list]')
    ? new URLSearchParams(location.search).get('command_id') || ''
    : '');
  const pendingCommandWatch = companyCommandId
    ? {id: companyCommandId, target: body.dataset.pendingCommandTarget || '', kind: 'company', done: false}
    : nodeCommandId
      ? {id: nodeCommandId, target: body.dataset.nodeId || '', kind: 'node', done: false}
      : null;
  const findNodeCommand = data => {
    const nodes = data.server_nodes || [];
    const target = pendingCommandWatch?.target;
    const candidates = target ? nodes.filter(item => String(item.id) === String(target)) : nodes;
    for (const node of candidates) {
      const command = (node.commands || []).find(item => String(item.id) === String(pendingCommandWatch.id));
      if (command) return {command, node};
    }
    return null;
  };
  const clearCommandTracking = () => {
    if (pendingCommandWatch?.kind === 'company') {
      delete body.dataset.pendingCommandId;
      delete body.dataset.pendingCommandTarget;
    } else {
      delete body.dataset.nodeCommandWatch;
    }
    const url = new URL(location.href);
    url.searchParams.delete('command_id');
    url.searchParams.delete('target_id');
    url.searchParams.delete('pending_command_id');
    url.searchParams.delete('pending_command_target');
    history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
  };
  if (pendingCommandWatch?.kind === 'node') {
    const row = document.querySelector(`[data-node-command-id="${CSS.escape(String(pendingCommandWatch.id))}"]`);
    if (row) {
      row.classList.add('command-row-watched');
      row.setAttribute('aria-current', 'true');
      window.setTimeout(() => row.scrollIntoView({block: 'center', behavior: prefersReducedMotion() ? 'auto' : 'smooth'}), 0);
    }
  }
  const updatePendingCommandWatch = data => {
    if (!pendingCommandWatch || pendingCommandWatch.done) return;
    const match = findNodeCommand(data);
    if (!match) return;
    const {command, node} = match;
    const displayCommand = command;
    const row = updateCommandRow(displayCommand);
    if (row && pendingCommandWatch.kind === 'node') {
      row.classList.add('command-row-watched');
      row.setAttribute('aria-current', 'true');
    }
    if (!['completed', 'failed'].includes(String(command.status || '').toLowerCase())) return;
    if (pendingCommandWatch.kind === 'company' && command.command_type === 'update_company' && command.status === 'completed') {
      const completedAt = Date.parse(command.completed_at || '');
      const snapshotAt = Date.parse(node.last_seen || '');
      if (Number.isFinite(completedAt) && Number.isFinite(snapshotAt) && snapshotAt <= completedAt) return;
    }
    pendingCommandWatch.done = true;
    const succeeded = String(command.status).toLowerCase() === 'completed';
    const detail = String(displayCommand.result_display || displayCommand.result || (succeeded ? 'Команда выполнена.' : 'Узел сообщил об ошибке без подробностей.'));
    const result = command.status_label && command.status_label !== detail ? `${command.status_label}. ${detail}` : detail;
    const staleRefreshState = succeeded && (
      command.status_class === 'warning'
      || (command.command_type === 'refresh_state' && nodeStateNeedsWarning(node))
    );
    if (pendingCommandWatch.kind === 'company' && succeeded) {
      const company = (data.companies || []).find(item => String(item.id) === String(body.dataset.companyId));
      if (company) {
        if (command.command_type === 'update_company' && !userIsWorking()) {
          clearCommandTracking();
          const url = new URL(location.href);
          url.searchParams.set('message', `Команда ${command.id}: ${result}`.slice(0, 500));
          location.replace(`${url.pathname}${url.search}${url.hash}`);
          return;
        }
        syncCompanySummary(company);
        syncCompanyControlForm(company);
      } else if (!userIsWorking()) {
        window.setTimeout(() => location.reload(), 500);
      }
    }
    showToast(`Команда ${command.id}: ${result}`, !succeeded ? 'danger' : staleRefreshState ? 'warning' : 'success', 8500);
    clearCommandTracking();
  };
  const applyPendingSnapshotReload = () => {
    const detail = document.querySelector('[data-component-detail][data-pending-snapshot-signature]');
    if (!detail || userIsWorking()) return false;
    detail.dataset.componentSnapshotSignature = detail.dataset.pendingSnapshotSignature;
    delete detail.dataset.pendingSnapshotSignature;
    location.reload();
    return true;
  };

  document.addEventListener('submit', event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
    if (form.dataset.submitting === 'true') {
      event.preventDefault();
      return;
    }
    form.dataset.submitting = 'true';
    form.setAttribute('aria-busy', 'true');
    form.querySelectorAll('button[type="submit"], input[type="submit"]').forEach(button => {
      button.disabled = true;
    });
  });
  document.addEventListener('close', event => {
    if (!(event.target instanceof HTMLDialogElement)) return;
    syncDialogScrollLock();
    window.setTimeout(applyPendingSnapshotReload, 0);
  }, true);

  const updateComponentRows = data => {
    for (const row of document.querySelectorAll('[data-component-row]')) {
      const components = row.dataset.componentRow === 'server_node' ? data.server_nodes : data.client_agents;
      const component = (components || []).find(item => String(item.id) === row.dataset.componentId);
      if (!component) continue;
      const status = row.querySelector('[data-component-status]');
      if (status) setBadge(status, componentStatusKey(component), component.status || (component.online ? 'Онлайн' : 'Не в сети'));
      const cells = {
        clusters: component.cluster_count,
        bases: component.base_count,
        sessions: component.session_count,
      };
      Object.entries(cells).forEach(([key, value]) => {
        const node = row.querySelector(`[data-component-field="${key}"]`);
        if (node && value !== undefined) node.textContent = value;
      });
      const lastSeen = row.querySelector('[data-component-last-seen]');
      if (lastSeen) {
        lastSeen.dataset.timestamp = component.last_seen || '';
        lastSeen.textContent = formatTimestamp(component.last_seen);
      }
    }
  };

  const updateComponentDetail = data => {
    const detail = document.querySelector('[data-component-detail]');
    if (!detail) return false;
    const kind = detail.dataset.componentDetail;
    const components = kind === 'server_node' ? data.server_nodes : data.client_agents;
    const component = (components || []).find(item => String(item.id) === detail.dataset.componentId);
    if (!component) return false;
    const status = detail.querySelector('[data-component-status]');
    if (status) setBadge(status, componentStatusKey(component), component.status || (component.online ? 'Онлайн' : 'Не в сети'));
    detail.querySelectorAll('[data-component-last-seen]').forEach(lastSeen => {
      lastSeen.dataset.timestamp = component.last_seen || '';
      lastSeen.textContent = formatTimestamp(component.last_seen);
    });    const fields = {
      clusters: component.cluster_count,
      bases: component.base_count,
      sessions: component.session_count,
    };
    Object.entries(fields).forEach(([key, value]) => {
      const node = detail.querySelector(`[data-component-field="${key}"]`);
      if (node && value !== undefined) node.textContent = value;
    });
    const componentState = String(component.state || '').toUpperCase();
    const disabledByCenter = componentState === 'DISABLED';
    const detachedByNode = componentState === 'DETACHED';
    const disabledNotice = detail.parentElement?.querySelector('[data-component-disabled]');
    if (disabledNotice) disabledNotice.hidden = !disabledByCenter;
    const detachedNotice = detail.parentElement?.querySelector('[data-component-detached]');
    if (detachedNotice) detachedNotice.hidden = !detachedByNode;
    const stale = detail.parentElement?.querySelector('[data-component-stale]');
    if (stale) stale.hidden = Boolean(component.online) || disabledByCenter || detachedByNode;
    document.querySelectorAll('[data-refresh-state-button]').forEach(button => {
      button.disabled = disabledByCenter || detachedByNode;
    });
    if (kind === 'server_node') (component.commands || []).forEach(command => updateCommandRow(command));
    const diagnosticError = String(component.last_error || '').trim();
    const diagnosticErrorRow = detail.querySelector('[data-component-last-error]');
    const diagnosticNoError = detail.querySelector('[data-component-no-error]');
    const diagnosticErrorText = detail.querySelector('[data-component-last-error-text]');
    if (diagnosticErrorRow) diagnosticErrorRow.hidden = !diagnosticError;
    if (diagnosticNoError) diagnosticNoError.hidden = Boolean(diagnosticError);
    if (diagnosticErrorText) diagnosticErrorText.textContent = diagnosticError;
    const signature = componentSignature(kind, component);
    if (signature !== detail.dataset.componentSnapshotSignature) {
      detail.dataset.pendingSnapshotSignature = signature;
      return applyPendingSnapshotReload();
    }
    return false;
  };

  document.querySelectorAll('[data-component-detail]').forEach(detail => {
    try {
      const initial = JSON.parse(detail.dataset.componentSnapshot || '{}');
      detail.dataset.componentSnapshotSignature = componentSignature(detail.dataset.componentDetail, initial);
    } catch (_error) {
      detail.dataset.componentSnapshotSignature = '';
    }
  });

  async function refresh() {
    document.querySelectorAll('[data-refresh-button]').forEach(button => button.disabled = true);
    try {
      const response = await fetch('/api/dashboard', {cache: 'no-store'});
      if (response.status === 401) { location.reload(); return; }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      updatePendingCommandWatch(data);
      if (data.available_bases.length !== initialBaseCount) { location.reload(); return; }
      if (isNodeListPage) {
        const currentNodeIds = (data.server_nodes || []).map(item => String(item.id)).sort().join('|');
        if (currentNodeIds !== initialNodeIds) { location.reload(); return; }
      }
      if (isAgentListPage) {
        const currentAgentIds = (data.client_agents || []).map(item => String(item.id)).sort().join('|');
        if (currentAgentIds !== initialAgentIds) { location.reload(); return; }
      }
      updateComponentRows(data);
      if (updateComponentDetail(data)) return;
      if (isControlCenter && isCompanyListPage) {
        const currentCompanySources = data.companies
          .map(company => `${company.id}:${company.source_node_id || ''}:${company.source_server_name || ''}:${company.source_server_host || ''}`)
          .sort()
          .join('|');
        if (currentCompanySources !== initialCompanySources) { location.reload(); return; }
      }
      if (isControlCenter && body.dataset.companyId && !data.companies.some(company => String(company.id) === String(body.dataset.companyId))) {
        location.reload();
        return;
      }
      setRasState(Boolean(data.last_updated), data.errors.length > 0, data.last_updated);
      document.querySelectorAll('[data-kpi="bases"]').forEach(node => node.textContent = data.available_bases.length);
      document.querySelectorAll('[data-kpi="sessions"]').forEach(node => node.textContent = data.total_user_sessions);
      document.querySelectorAll('[data-kpi="ignored-sessions"]').forEach(node => node.textContent = data.total_ignored_sessions);
      document.querySelectorAll('[data-kpi="offline-nodes"]').forEach(node => node.textContent = data.offline_node_count);
      document.querySelectorAll('[data-kpi="problems"]').forEach(node => node.textContent = data.problem_count);
      updateCompanyRows(data.companies);
      renderCompanySessions(data.companies);
      renderAllSessions(data.all_sessions);
    } catch (error) {
      setRasState(false, true, null);
    } finally {
      document.querySelectorAll('[data-refresh-button]').forEach(button => button.disabled = false);
    }
  }

  const manualRefresh = async () => {
    try {
      await fetch('/api/refresh', {method: 'POST'});
    } finally {
      await refresh();
    }
  };
  if (!isServerNode) document.querySelectorAll('[data-refresh-button]').forEach(button => button.addEventListener('click', manualRefresh));
  updateTimestamps();
  updateDurations();
  if (!isServerNode) refresh();
  window.setInterval(updateDurations, 1000);
  if (!isServerNode) window.setInterval(refresh, 2000);
})();
