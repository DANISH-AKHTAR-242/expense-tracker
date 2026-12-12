'use strict';

const $ = (id) => document.getElementById(id);
let csrf = '';
let state = null;
let configured = false;
let noticeTimer;
let pendingEvent = null;
const labels = {
  agreement: 'Project agreement',
  receipt: 'Money received',
  expense: 'Expense paid',
  transfer: 'Transfer between accounts',
  card_payment: 'Pay credit card',
  customer_advance: 'Customer advance received',
  vendor_advance: 'Supplier prepayment',
  customer_bill: 'Customer bill',
  vendor_bill: 'Supplier bill',
  customer_payment: 'Customer bill payment received',
  vendor_payment: 'Supplier bill payment',
  apply_advance: 'Apply an advance to a bill',
  customer_credit: 'Customer credit',
  vendor_credit: 'Supplier credit',
  refund: 'Refund an unallocated customer advance',
  owner_contribution: 'Owner contribution',
  owner_withdrawal: 'Owner withdrawal',
  partner_contribution: 'Partner contribution',
  partner_expense: 'Project expense paid by partner',
  partner_reimbursement: 'Partner reimbursement',
  loan_received: 'Loan received',
  loan_repayment: 'Loan repayment',
  loan_lent: 'Loan given',
  loan_collection: 'Loan repayment received',
  investment_purchase: 'Investment purchase',
  investment_sale: 'Investment sale',
  reversal: 'Reverse a posted entry',
  opening_customer_bill: 'Opening customer bill',
  opening_vendor_bill: 'Opening supplier bill',
  opening_customer_advance: 'Opening customer advance',
  opening_vendor_advance: 'Opening supplier prepayment',
};
const cfg = {
  agreement: {
    project: true,
    party: true,
    reference: true,
    help: 'An agreement records the commitment. It does not by itself move money or create a bill.',
  },
  receipt: { account: true, party: true, reference: true, agreement: true },
  expense: { account: true, party: true, reference: true },
  transfer: {
    account: true,
    target: true,
    help: 'Choose two accounts in this business. The transfer is recorded once.',
  },
  card_payment: { account: true, target: true, help: 'Choose the payment account and the card being paid.' },
  customer_advance: { account: true, party: true, reference: true, agreement: true },
  vendor_advance: { account: true, party: true, reference: true },
  customer_bill: { party: true, reference: true, due: true, agreement: true },
  vendor_bill: { party: true, reference: true, due: true },
  customer_payment: { account: true, related: true, help: 'Choose the customer bill this payment settles.' },
  vendor_payment: { account: true, related: true, help: 'Choose the supplier bill this payment settles.' },
  apply_advance: {
    related: true,
    advance: true,
    help: 'Choose the bill and the related advance. Applying an advance does not move money again.',
  },
  customer_credit: {
    related: true,
    help: 'Link the credit to the customer bill. A credit is not a cash refund.',
  },
  vendor_credit: { related: true, help: 'Link the credit to the supplier bill.' },
  refund: {
    account: true,
    related: true,
    help: 'Refunds are limited to an unallocated customer advance. Choose the original advance.',
  },
  owner_contribution: { account: true, party: true, reference: true },
  owner_withdrawal: { account: true, party: true, reference: true },
  partner_contribution: { account: true, party: true, reference: true },
  partner_expense: {
    project: true,
    party: true,
    reference: true,
    help: 'Record a project expense paid personally by a partner. This creates a reimbursable partner position, not a business cash payment.',
  },
  partner_reimbursement: {
    account: true,
    related: true,
    help: 'Choose the linked project expense paid by the partner.',
  },
  loan_received: { account: true, party: true, reference: true },
  loan_repayment: { account: true, party: true, reference: true, interest: true },
  loan_lent: { account: true, party: true, reference: true },
  loan_collection: { account: true, party: true, reference: true },
  investment_purchase: { account: true, party: true, reference: true },
  investment_sale: { account: true, party: true, reference: true },
  reversal: {
    related: true,
    help: 'A posted entry is not erased. Select it to fill the original amount. Reverse dependent entries first, then provide a reason.',
  },
  opening_customer_bill: { party: true, reference: true, due: true, agreement: true },
  opening_vendor_bill: { party: true, reference: true, due: true },
  opening_customer_advance: { party: true, reference: true, agreement: true },
  opening_vendor_advance: { party: true, reference: true },
};
function today() {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
}
function el(tag, content, cls) {
  const n = document.createElement(tag);
  if (content !== undefined && content !== null) n.textContent = String(content);
  if (cls) n.className = cls;
  return n;
}
function flash(message, error = false) {
  const n = $('notice');
  n.textContent = message;
  n.classList.toggle('error', error);
  n.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(
    () => {
      n.hidden = true;
    },
    error ? 7000 : 3200,
  );
}
function money(paise) {
  if (paise === null || paise === undefined || !Number.isSafeInteger(paise)) return 'Needs review';
  const value = BigInt(paise),
    negative = value < 0n,
    absolute = negative ? -value : value;
  return `${negative ? '-' : ''}₹${new Intl.NumberFormat('en-IN').format(absolute / 100n)}.${String(absolute % 100n).padStart(2, '0')}`;
}
function readPaise(value) {
  const raw = value.trim().replace(/^₹\s*/, '');
  if (!/^(?:\d+|\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$/.test(raw))
    throw new Error('Enter rupees with up to two decimal places, such as 1,25,000.50.');
  const [whole, decimal = ''] = raw.replaceAll(',', '').split('.');
  const n = BigInt(whole) * 100n + BigInt(decimal.padEnd(2, '0'));
  if (n > 9_000_000_000_000_000n) throw new Error('The amount is too large.');
  return Number(n);
}
async function api(path, options = {}) {
  const headers = {
    ...(options.body ? { 'Content-Type': 'application/json' } : {}),
    ...(options.method === 'POST' && csrf ? { 'X-CSRF-Token': csrf } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(path, { ...options, headers, credentials: 'same-origin' });
  if (!response.ok) {
    let message = 'Request failed. Please try again.';
    try {
      const data = await response.json();
      message = data.error || message;
    } catch {}
    if (response.status === 401) await session();
    throw new Error(message);
  }
  return response.json();
}
async function post(path, body = {}) {
  return api(path, { method: 'POST', body: JSON.stringify(body) });
}
function setOptions(select, items, placeholder, selected = '') {
  select.replaceChildren();
  if (placeholder !== null) {
    const o = el('option', placeholder);
    o.value = '';
    select.append(o);
  }
  for (const item of items) {
    const o = el('option', item.label);
    o.value = String(item.value);
    select.append(o);
  }
  select.value = String(selected || '');
}

const views = {
  overview: 'Overview',
  activity: 'Activity',
  record: 'Record activity',
  accounts: 'Accounts & setup',
  reports: 'Reports & backup',
};
let view = 'overview',
  showingOpen = false,
  busy = false;
const ws = () => state.workspaces.find((x) => x.id === state.workspace_id);
const projectName = (id) => state.projects.find((x) => x.id === id)?.name;
const accountName = (id) => state.accounts.find((x) => x.id === id)?.name;
const selection = () => ({
  workspace_id: state.workspace_id,
  project_id: state.project_id,
  start: state.start,
  end: state.end,
});
const dateFormat = new Intl.DateTimeFormat('en-IN', {
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC',
});
function dateLabel(value) {
  return value ? dateFormat.format(new Date(value + 'T00:00:00Z')) : '—';
}
function join(...parts) {
  return parts.filter(Boolean).join(' · ');
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('icon');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', '#i-' + name);
  svg.append(use);
  return svg;
}
function glyph(name) {
  const n = el('span', null, 'glyph ' + name);
  n.append(icon(name));
  return n;
}
function decimal(paise) {
  if (!Number.isSafeInteger(paise)) throw new Error('Check this amount before proceeding.');
  const n = BigInt(paise);
  return `${n / 100n}.${String(n % 100n).padStart(2, '0')}`;
}
function action(text, fn, cls = 'text-button') {
  const button = el('button', text, cls);
  button.type = 'button';
  button.addEventListener('click', () => run(fn));
  return button;
}
function empty(target, text, link, destination) {
  const box = el('div', text, 'empty-state');
  if (link) box.append(action(link, () => showView(destination)));
  target.append(box);
}
function showView(name, focus = true) {
  view = name;
  for (const key of Object.keys(views)) {
    $('view-' + key).hidden = key !== name;
    const button = document.querySelector(`[data-view="${key}"]`);
    if (key === name) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  const workspace = ws(),
    project = projectName(state.project_id);
  const isReport = ['overview', 'reports', 'activity'].includes(name);
  $('page-title').textContent = views[name];
  $('page-subtitle').textContent = !workspace
    ? 'Local finance tracker'
    : join(
        workspace.name,
        name === 'accounts'
          ? 'Tracking since ' + dateLabel(workspace.start_date)
          : name === 'record'
            ? project || (workspace.kind === 'business' ? 'No project selected' : 'Personal')
            : project || (workspace.kind === 'business' ? 'All projects' : 'Personal'),
        isReport ? dateLabel(state.start) + ' – ' + dateLabel(state.end) : '',
      );
  $('filters').hidden = !workspace || name === 'accounts' || (!isReport && workspace.kind === 'personal');
  $('project-wrap').hidden = workspace?.kind !== 'business';
  $('project-select').options[0].textContent = name === 'record' ? 'No project' : 'All projects';
  $('dates').hidden = !isReport;
  $('quick-record').hidden = name === 'record' || !workspace;
  updateDateHint();
  if (focus) {
    $('notice').hidden = true;
    $('page-title').focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
}
function renderAccounts(container) {
  container.replaceChildren();
  for (const a of state.accounts) {
    const row = el('div', null, 'account-row');
    const info = el('div');
    info.append(
      el('strong', a.name),
      el(
        'small',
        join(
          a.kind === 'card' ? 'Credit card · Amount owed' : a.kind[0].toUpperCase() + a.kind.slice(1),
          a.verified ? 'Opening verified' : 'Opening unverified',
        ),
        a.verified ? '' : 'unverified',
      ),
    );
    row.append(glyph(a.kind), info, el('b', money(a.balance_paise)));
    container.append(row);
  }
  if (!state.accounts.length) empty(container, 'Your opening balances will appear here.');
}
function renderOverview() {
  $('empty-onboarding').hidden = !!ws();
  $('overview-content').hidden = !ws();
  if (!ws()) return;
  $('setup-hint').hidden = !!state.accounts.length;
  $('open-cutoff').textContent = 'As of ' + dateLabel(state.end) + ', including older items';
  $('account-cutoff').textContent = 'As of ' + dateLabel(state.end);
  const s = state.summary;
  const metrics = {
    in: 'cash_in',
    out: 'cash_out',
    net: 'net_cash',
    receivable: 'receivable',
    payable: 'payable',
    'customer-advance': 'customer_advance',
    'vendor-advance': 'vendor_advance',
    'partner-payable': 'partner_payable',
    agreement: 'agreement',
    collected: 'contract_collected',
    uncollected: 'uncollected',
    excess: 'contract_excess',
  };
  for (const [id, key] of Object.entries(metrics)) $('metric-' + id).textContent = money(s[key + '_paise']);
  $('contract-review').hidden = s.contract_attribution_complete;
  $('excess-row').hidden = !s.contract_excess_paise;
  $('contract-panel').hidden = !state.project_id && !s.agreement_paise;
  $('balance-panel').hidden = !!state.project_id;
  renderAccounts($('balances'));
  const overdue = state.open_items.filter((x) => x.status === 'Overdue').length;
  $('overdue').hidden = !overdue;
  $('overdue').textContent = `${overdue} overdue · Review bills →`;
  const recent = $('recent-list');
  recent.replaceChildren();
  if (!state.events.length) empty(recent, 'No activity in this period.', 'Record activity', 'record');
  for (const item of state.events.slice(-5).reverse()) recent.append(eventRow(item));
}
function eventRow(item) {
  const incoming = item.cash_in_paise > 0,
    outgoing = item.cash_out_paise > 0;
  const direction = incoming ? 'in' : outgoing ? 'out' : item.kind === 'transfer' ? 'net' : 'reports';
  const row = el('div', null, 'activity-row'),
    desc = el('div');
  desc.append(
    el('strong', item.kind === 'reversal' ? 'Reversal of entry #' + item.related_id : labels[item.kind]),
    el('small', join(dateLabel(item.date), item.party, item.reference, projectName(item.project_id))),
  );
  const amount = el('div', null, 'amount ' + direction);
  amount.append(
    el('strong', (incoming ? '+' : outgoing ? '−' : '') + money(item.amount_paise)),
    el('small', incoming ? 'Cash in' : outgoing ? 'Cash out' : 'No net cash change'),
  );
  row.append(glyph(direction), desc, amount);
  return row;
}
function detailsFor(item) {
  const details = el('details'),
    title = el('summary');
  title.append(eventRow(item));
  details.append(title);
  const info = el('div', null, 'entry-details');
  const reversed = reversals.get(item.id);
  const fields = {
    Entry: '#' + item.id,
    Account: [accountName(item.account_id), accountName(item.target_account_id)].filter(Boolean).join(' → '),
    'Due date': item.due_date && dateLabel(item.due_date),
    'Related entry': item.related_id && '#' + item.related_id,
    Advance: item.advance_id && '#' + item.advance_id,
    Agreement: item.agreement_id && '#' + item.agreement_id,
    'Reversed by': reversed && '#' + reversed.id,
    Notes: item.note,
  };
  for (const [label, value] of Object.entries(fields)) {
    if (value) {
      const pair = el('div');
      pair.append(el('small', label), el('span', value));
      info.append(pair);
    }
  }
  if (item.kind !== 'reversal' && !reversed)
    info.append(action('Reverse entry', () => linkedEntry('reversal', item)));
  details.append(info);
  return details;
}
function openRow(item) {
  const row = el('div', null, 'open-row'),
    desc = el('div');
  desc.append(
    el('strong', item.party),
    el('small', join(labels[item.kind], item.reference, projectName(item.project_id))),
    el('small', join('Issued ' + dateLabel(item.date), item.due_date && 'Due ' + dateLabel(item.due_date))),
  );
  const amount = el('div', null, 'amount');
  amount.append(el('strong', money(item.remaining_paise)), el('small', 'of ' + money(item.amount_paise)));
  const status = el('span', item.status, 'badge');
  if (item.status === 'Overdue') status.classList.add('warning');
  if (item.status === 'Due today') status.classList.add('today');
  row.append(desc, status, amount);
  const kind = item.kind.replace(/^opening_/, '');
  const next = {
    customer_bill: ['Collect', 'customer_payment'],
    vendor_bill: ['Pay', 'vendor_payment'],
    partner_expense: ['Reimburse', 'partner_reimbursement'],
    customer_advance: ['Refund', 'refund'],
  }[kind];
  const buttons = el('div', null, 'row-actions');
  if (next) buttons.append(action(next[0], () => linkedEntry(next[1], item), 'button secondary'));
  if (kind.endsWith('bill') && matchingAdvances(item).length)
    buttons.append(action('Apply advance', () => linkedEntry('apply_advance', item)));
  row.append(buttons);
  return row;
}
let reversals = new Map();
function setActivity(open = false, filter = '') {
  showingOpen = open;
  $('transactions-tab').setAttribute('aria-pressed', String(!open));
  $('items-tab').setAttribute('aria-pressed', String(open));
  $('transactions-tab').textContent = 'Transactions (' + state.events.length + ')';
  $('items-tab').textContent = 'Open items (' + state.open_items.length + ')';
  $('search').value = '';
  $('search').placeholder = open
    ? 'Search party, reference or project'
    : 'Search party, reference, project or notes';
  const values = open ? state.open_items.map((x) => x.status) : state.events.map((x) => x.kind);
  setOptions(
    $('type-filter'),
    Array.from(new Set(values), (value) => ({ value, label: open ? value : labels[value] })),
    open ? 'All statuses' : 'All activity types',
    filter,
  );
  renderActivity();
}
function renderActivity() {
  const filter = $('type-filter').value,
    search = $('search').value.trim().toLowerCase();
  const list = $('activity-list');
  list.replaceChildren();
  const items = showingOpen ? state.open_items : state.events;
  const matches = items.filter(
    (x) =>
      (!filter || (showingOpen ? x.status : x.kind) === filter) &&
      join(
        '#' + x.id,
        labels[x.kind],
        x.party,
        x.reference,
        x.note,
        projectName(x.project_id),
        accountName(x.account_id),
        accountName(x.target_account_id),
      )
        .toLowerCase()
        .includes(search),
  );
  if (showingOpen) matches.sort((a, b) => (a.due_date || '9999').localeCompare(b.due_date || '9999'));
  else matches.reverse();
  $('activity-caption').textContent = join(
    `${matches.length} of ${items.length}${showingOpen ? ' open as of ' + dateLabel(state.end) : ' in this period'}`,
    showingOpen
      ? 'Remaining amounts include earlier open items.'
      : 'Select an entry for details and corrections.',
  );
  $('clear-search').hidden = !search && !filter;
  if (!matches.length)
    empty(
      list,
      items.length
        ? 'No matches. Try another search or clear the filter.'
        : showingOpen
          ? 'No open items at this date.'
          : 'No activity in this period.',
    );
  for (const item of matches) list.append(showingOpen ? openRow(item) : detailsFor(item));
}

const groups = {
  Everyday: ['expense', 'receipt', 'transfer', 'card_payment'],
  'Projects and bills': [
    'agreement',
    'customer_bill',
    'vendor_bill',
    'customer_payment',
    'vendor_payment',
    'customer_credit',
    'vendor_credit',
  ],
  Advances: ['customer_advance', 'vendor_advance', 'apply_advance', 'refund'],
  'Owner and partners': [
    'owner_contribution',
    'owner_withdrawal',
    'partner_contribution',
    'partner_expense',
    'partner_reimbursement',
  ],
  'Loans and investments': [
    'loan_received',
    'loan_repayment',
    'loan_lent',
    'loan_collection',
    'investment_purchase',
    'investment_sale',
  ],
  'Opening items': [
    'opening_customer_bill',
    'opening_vendor_bill',
    'opening_customer_advance',
    'opening_vendor_advance',
  ],
  Corrections: ['reversal'],
};
for (const [group, kinds] of Object.entries(groups)) {
  const optgroup = el('optgroup');
  optgroup.label = group;
  for (const kind of kinds) optgroup.append(new Option(labels[kind], kind));
  $('event-kind').append(optgroup);
}
const eventFields = {
  account: 'account_id',
  target: 'target_account_id',
  related: 'related_id',
  advance: 'advance_id',
  agreement: 'agreement_id',
  party: 'party',
  reference: 'reference',
  due: 'due_date',
  interest: 'interest_paise',
};
function optionLabel(item) {
  return join(
    '#' + item.id,
    dateLabel(item.date),
    labels[item.kind],
    item.party,
    item.reference,
    money(item.remaining_paise ?? item.amount_paise),
  );
}
function optionsFrom(items) {
  return items.map((item) => ({ value: item.id, label: optionLabel(item) }));
}
function matchingAdvances(bill) {
  if (!bill) return [];
  const kind = bill.kind.replace(/^opening_/, '').replace('_bill', '_advance');
  return state.open_items.filter(
    (a) =>
      a.kind.replace(/^opening_/, '') === kind &&
      a.project_id === bill.project_id &&
      a.party.toLowerCase() === bill.party.toLowerCase() &&
      a.agreement_id === bill.agreement_id,
  );
}
function relatedItems(kind) {
  if (kind === 'reversal') return state.reversible_events;
  const types = {
    customer_payment: ['customer_bill'],
    customer_credit: ['customer_bill'],
    vendor_payment: ['vendor_bill'],
    vendor_credit: ['vendor_bill'],
    apply_advance: ['customer_bill', 'vendor_bill'],
    refund: ['customer_advance'],
    partner_reimbursement: ['partner_expense'],
  };
  return state.open_items.filter((x) => types[kind]?.includes(x.kind.replace(/^opening_/, '')));
}
function setTargets() {
  const card = $('event-kind').value === 'card_payment';
  const targets = state.accounts.filter(
    (a) => (a.kind === 'card') === card && a.id !== Number($('event-account').value),
  );
  $('event-target-wrap').firstChild.textContent = card ? 'Credit card' : 'To account';
  setOptions(
    $('event-target'),
    targets.map((a) => ({ value: a.id, label: a.name })),
    card ? 'Select a card' : 'Select an account',
  );
}
function selectedRelated() {
  return relatedItems($('event-kind').value).find((x) => x.id === Number($('event-related').value));
}
function selectRelated() {
  const kind = $('event-kind').value,
    item = selectedRelated();
  if (kind === 'reversal') $('event-amount').value = item ? decimal(item.amount_paise) : '';
  if (kind === 'apply_advance') {
    const choices = matchingAdvances(item);
    setOptions(
      $('event-advance'),
      optionsFrom(choices),
      !item ? 'Choose a bill first' : choices.length ? 'Select an advance' : 'No matching advance',
      choices.length === 1 ? choices[0].id : '',
    );
  }
  showAvailable();
}
function availableAmount() {
  const kind = $('event-kind').value;
  if (!cfg[kind].related || kind === 'reversal') return;
  const remaining = selectedRelated()?.remaining_paise;
  if (kind !== 'apply_advance') return remaining;
  const advance = state.open_items.find((x) => x.id === Number($('event-advance').value));
  if (advance && remaining != null) return Math.min(advance.remaining_paise, remaining);
}
function showAvailable() {
  const value = availableAmount();
  $('remaining').hidden = value == null;
  $('available').textContent = 'Available as of ' + dateLabel(state.end) + ' · ' + money(value);
  const kind = $('event-kind').value;
  if (kind === 'apply_advance' && selectedRelated() && $('event-advance').options.length === 1) {
    $('blocker').textContent = 'No matching advance for this bill. Check the party, project and agreement.';
    $('blocker').hidden = false;
  } else if (kind === 'apply_advance' && $('event-related').options.length > 1) $('blocker').hidden = true;
}
function entryBlocker(kind, accounts, related) {
  if (!ws()) return 'Add a workspace first.';
  if (cfg[kind].project && !state.project_id) return 'Select a project above or add one in Accounts & setup.';
  if (cfg[kind].account && !accounts.length) return 'Add a suitable account in Accounts & setup first.';
  if (kind === 'transfer' && accounts.length < 2)
    return 'Add two different cash, bank or wallet accounts first.';
  if (kind === 'card_payment' && !state.accounts.some((x) => x.kind === 'card'))
    return 'Add a credit card first.';
  if (cfg[kind].related && !related.length)
    return (
      'No eligible entries in this selection as of ' +
      dateLabel(state.end) +
      '. Check the project or change the date in Activity.'
    );
  return '';
}
function entryDate() {
  return ws()?.start_date > today() ? ws().start_date : today();
}
function refreshEventFields() {
  const kind = $('event-kind').value,
    c = cfg[kind];
  const sameProject = (x) => x.project_id === state.project_id;
  const agreements = state.agreements.filter(sameProject);
  for (const field of Object.keys(eventFields)) {
    const enabled = !!c[field] && (field !== 'agreement' || agreements.length > 0);
    $('event-' + field + '-wrap').hidden = !enabled;
    const control = $('event-' + field);
    control.disabled = !enabled;
    control.required = enabled && ['account', 'target', 'related', 'advance'].includes(field);
  }
  const opening = kind.startsWith('opening_');
  const partyRequired =
    opening ||
    ['customer_advance', 'vendor_advance', 'customer_bill', 'vendor_bill', 'partner_expense'].includes(kind);
  $('event-party').required = partyRequired;
  $('event-party-wrap').firstChild.textContent = 'Party' + (partyRequired ? '' : ' (optional)');
  $('event-date').min = ws()?.start_date || '';
  if (opening || $('event-date').readOnly || !$('event-date').value)
    $('event-date').value = opening ? ws()?.start_date || '' : entryDate();
  $('event-date').readOnly = opening;
  $('event-amount').required = true;
  $('event-amount').readOnly = kind === 'reversal';
  $('event-note').required = kind === 'reversal';
  $('event-note-wrap').firstChild.textContent =
    kind === 'reversal' ? 'Reason for reversal' : 'Notes (optional)';
  $('event-note').placeholder =
    kind === 'reversal' ? 'Explain why this entry is being reversed' : 'Optional details';
  $('event-account-wrap').firstChild.textContent = c.target ? 'From account' : 'Account';
  $('event-title').textContent = labels[kind];
  $('event-help').textContent =
    c.help ||
    {
      expense:
        'For an existing supplier bill, use Pay in Open items. For UPI, select the account that funded the payment.',
      receipt:
        'For an existing customer bill, use Collect in Open items. Link other project receipts to their agreement when applicable.',
      vendor_bill:
        'Enter the full bill amount. Use Pay in Open items for each payment, including any amount paid today.',
      customer_bill: 'Enter the full bill amount. Use Open items to collect payments or apply an advance.',
      loan_repayment: 'Enter the entire repayment as the amount, then specify how much of it is interest.',
    }[kind] ||
    (opening
      ? 'Opening items use the workspace start date. Include only the amount still open on that date.'
      : 'Check the date, workspace and project before you save.');
  const accounts = state.accounts.filter((a) => kind === 'expense' || a.kind !== 'card');
  setOptions(
    $('event-account'),
    accounts.map((x) => ({ value: x.id, label: join(x.name, x.kind) })),
    'Select an account',
  );
  setTargets();
  const related = relatedItems(kind).filter(sameProject);
  setOptions($('event-related'), optionsFrom(related), 'Select an item');
  setOptions($('event-agreement'), optionsFrom(agreements), 'Not linked to an agreement');
  const blocker = entryBlocker(kind, accounts, related);
  $('blocker').textContent = blocker;
  $('blocker').hidden = !blocker;
  $('event-form').querySelector('[type=submit]').disabled = !!blocker;
  for (const b of document.querySelectorAll('[data-kind]'))
    b.setAttribute('aria-pressed', String(b.dataset.kind === kind));
  selectRelated();
}
function resetEntry(kind = 'expense') {
  $('event-form').reset();
  $('event-kind').value = kind;
  $('event-date').value = entryDate();
  refreshEventFields();
}
function hasDraft() {
  return [
    'party',
    'note',
    'reference',
    'amount',
    'related',
    'account',
    'advance',
    'agreement',
    'interest',
    'due',
    'target',
  ].some((field) => $('event-' + field).value);
}
function discardOK() {
  return !hasDraft() || confirm('Discard the unfinished entry? Nothing in this form has been saved.');
}
async function linkedEntry(kind, item) {
  if (!discardOK()) return;
  if (item.project_id !== state.project_id) await loadState({ ...selection(), project_id: item.project_id });
  resetEntry(kind);
  $('event-related').value = String(item.id);
  if (!$('event-related').value) throw new Error('This item has changed. Review Activity and try again.');
  selectRelated();
  showView('record');
  if (kind !== 'reversal') $('event-amount').focus();
}
async function saveEntry() {
  const kind = $('event-kind').value;
  if (cfg[kind].project && !state.project_id) throw new Error('Select a project first.');
  const payload = {
    workspace_id: state.workspace_id,
    kind,
    date: $('event-date').value,
    amount_paise: readPaise($('event-amount').value),
  };
  if (!payload.amount_paise) throw new Error('Enter an amount greater than zero.');
  if (state.project_id) payload.project_id = state.project_id;
  for (const [field, key] of Object.entries(eventFields)) {
    const input = $('event-' + field),
      value = input.value.trim();
    if (!input.disabled && value)
      payload[key] = key.endsWith('_id') ? Number(value) : field === 'interest' ? readPaise(value) : value;
  }
  if ($('event-note').value.trim()) payload.note = $('event-note').value.trim();
  if (
    kind === 'reversal' &&
    !confirm('Reverse this posted entry? The original and reversal will remain in your history.')
  )
    return;
  const signature = JSON.stringify(payload);
  if (!pendingEvent || pendingEvent.signature !== signature)
    pendingEvent = { signature, key: crypto.randomUUID() };
  payload.key = pendingEvent.key;
  await post('/api/events', payload);
  pendingEvent = null;
  resetEntry();
  const outside = payload.date < state.start || payload.date > state.end;
  const params = selection();
  if (payload.date < params.start) params.start = payload.date;
  if (payload.date > params.end) params.end = payload.date;
  await refreshSaved(params);
  showView('activity');
  flash('Entry saved.' + (outside ? ' Dates expanded to show it.' : ''));
}

function updateDateHint() {
  const dirty = !!ws() && ($('start-date').value !== state.start || $('end-date').value !== state.end);
  $('date-hint').hidden = !dirty || $('dates').hidden || $('filters').hidden;
  $('export-button').disabled = dirty || ws()?.kind !== 'business';
}
function periodStart(period) {
  const start = ws().start_date;
  if (period === 'today') return today();
  if (period === 'month') return [start, today().slice(0, 8) + '01'].sort().pop();
  return start;
}
function restoreFilters() {
  $('workspace-select').value = state.workspace_id || '';
  $('project-select').value = state.project_id || '';
  $('start-date').value = state.start || '';
  $('end-date').value = state.end || '';
  $('start-date').min = $('end-date').min = ws()?.start_date || '';
  $('period').value =
    ws() && state.end === today()
      ? ['all', 'month', 'today'].find((k) => periodStart(k) === state.start) || 'custom'
      : 'custom';
  for (const option of $('period').options)
    option.disabled = option.value !== 'custom' && ws()?.start_date > today();
  updateDateHint();
}
function render() {
  const workspace = ws(),
    business = workspace?.kind === 'business';
  setOptions(
    $('workspace-select'),
    state.workspaces.map((x) => ({
      value: x.id,
      label: x.name + (x.kind === 'personal' ? ' · Personal' : ''),
    })),
    workspace ? null : 'No workspace',
  );
  $('workspace-select').disabled = !workspace;
  setOptions(
    $('project-select'),
    state.projects.map((x) => ({ value: x.id, label: x.name })),
    'All projects',
  );
  restoreFilters();
  for (const key of ['activity', 'record'])
    document.querySelector(`[data-view="${key}"]`).disabled = !workspace;
  $('project-form').closest('section').hidden = !business;
  $('account-form').closest('section').hidden = !workspace;
  $('account-list').closest('section').hidden = !workspace;
  $('balance-date').textContent = dateLabel(state.end);
  renderAccounts($('account-list'));
  renderOverview();
  reversals = new Map(state.events.filter((e) => e.kind === 'reversal').map((e) => [e.related_id, e]));
  setActivity(view === 'activity' && showingOpen);
  resetEntry();
  $('review-workspace').textContent = workspace?.name || 'No workspace';
  $('review-project').textContent = projectName(state.project_id) || 'Whole workspace';
  $('review-dates').textContent = dateLabel(state.start) + ' – ' + dateLabel(state.end);
  $('review-counts').textContent = join(
    state.events.length + (state.events.length === 1 ? ' transaction' : ' transactions'),
    state.open_items.length + (state.open_items.length === 1 ? ' open item' : ' open items'),
  );
  $('report-note').textContent = !business
    ? 'Select a business workspace to export an Excel report.'
    : state.project_id
      ? 'Project reports use anonymous party labels and omit account details, private notes and original references. Review the file before sharing.'
      : 'Private business report. Includes accounts and all projects. Select one project above for a report with anonymous party labels.';
  showView(view, false);
}
function queryFor(params) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params))
    if (value != null && value !== '') query.set(key, String(value));
  return query;
}
async function loadState(params = {}) {
  let data = await api('/api/state?' + queryFor(params));
  if (!data.workspace_id && data.workspaces.length)
    data = await api('/api/state?workspace_id=' + data.workspaces[0].id);
  if (data.workspace_id !== state?.workspace_id) {
    $('project-form').reset();
    $('account-form').reset();
    openingLabel();
  }
  state = data;
  render();
}
async function refreshSaved(params) {
  try {
    await loadState(params);
  } catch (error) {
    throw new Error('Saved. Reload to see updated records before adding anything else. ' + error.message);
  }
}
async function changeScope(params) {
  try {
    if (!discardOK()) {
      restoreFilters();
      return;
    }
    const kind =
      view === 'record' && params.workspace_id === state.workspace_id ? $('event-kind').value : null;
    await loadState(params);
    if (kind) resetEntry(kind);
  } catch (error) {
    restoreFilters();
    throw error;
  }
}
async function session() {
  const s = await api('/api/session');
  configured = !!s.configured;
  csrf = s.csrf || '';
  $('app').hidden = true;
  if (s.authenticated) {
    await loadState();
    $('auth-screen').hidden = true;
    $('app').hidden = false;
    showView('overview');
  } else {
    state = null;
    pendingEvent = null;
    $('auth-screen').hidden = false;
    document.querySelectorAll('form').forEach((f) => f.reset());
    $('new-workspace-date').value = today();
    $('auth-title').textContent = configured ? 'Welcome back' : 'Create your password';
    $('auth-description').textContent = configured
      ? 'Sign in to your finance workspace.'
      : 'Use at least 12 characters. Keep a safe copy of your password because there is no reset service.';
    $('auth-submit').textContent = configured ? 'Sign in →' : 'Create owner account →';
    $('password').autocomplete = configured ? 'current-password' : 'new-password';
    $('password').minLength = configured ? 1 : 12;
    $('confirm-wrap').hidden = $('confirm-password').disabled = configured;
    $('confirm-password').required = !configured;
    togglePassword();
    $('password').focus();
  }
}
function togglePassword() {
  for (const field of ['password', 'confirm-password'])
    $(field).type = $('show-password').checked ? 'text' : 'password';
}
function openingLabel() {
  $('opening-label').textContent =
    $('new-account-kind').value === 'card' ? 'Opening amount owed (₹)' : 'Opening balance (₹)';
}
async function run(fn) {
  if (busy) return;
  busy = true;
  const active = document.activeElement;
  for (const node of [$('app'), $('auth-form')]) {
    node.inert = true;
    node.setAttribute('aria-busy', 'true');
  }
  try {
    await fn();
  } catch (error) {
    flash(error.message || 'Please try again.', true);
  } finally {
    busy = false;
    for (const node of [$('app'), $('auth-form')]) {
      node.inert = false;
      node.removeAttribute('aria-busy');
    }
    if (document.activeElement === document.body) {
      if (!$('auth-screen').hidden) $('password').focus();
      else if (active?.getClientRects().length && active !== document.body)
        active.focus({ preventScroll: true });
      else $('page-title').focus({ preventScroll: true });
    }
  }
}
function bindForm(id, handler) {
  $(id).addEventListener('submit', (event) => {
    event.preventDefault();
    run(handler);
  });
}
$('show-password').addEventListener('change', togglePassword);
bindForm('auth-form', async () => {
  const password = $('password').value;
  if (!configured && password !== $('confirm-password').value)
    throw new Error('Passwords do not match. Enter the same password twice.');
  await post(configured ? '/api/login' : '/api/setup', { password });
  $('auth-form').reset();
  await session();
});
$('logout-button').addEventListener('click', () =>
  run(async () => {
    await post('/api/logout');
    location.reload();
  }),
);
bindForm('workspace-form', async () => {
  if (!discardOK()) return;
  const start_date = $('new-workspace-date').value;
  const result = await post('/api/workspaces', {
    name: $('new-workspace-name').value.trim(),
    kind: $('new-workspace-kind').value,
    start_date,
  });
  $('workspace-form').reset();
  $('new-workspace-date').value = today();
  await refreshSaved({ workspace_id: result.id });
  flash('Workspace added. Add an account to record payments.');
});
bindForm('project-form', async () => {
  if (!ws() || !discardOK()) return;
  const result = await post('/api/projects', {
    workspace_id: state.workspace_id,
    name: $('new-project-name').value.trim(),
    property: $('new-project-property').value.trim(),
  });
  $('project-form').reset();
  await refreshSaved({ ...selection(), project_id: result.id });
  flash('Project added and selected.');
});
$('new-account-kind').addEventListener('change', openingLabel);
bindForm('account-form', async () => {
  if (!ws()) return;
  // Adding a missing account should leave the owner's unfinished entry intact.
  const draft = Array.from($('event-form').querySelectorAll('input,select'), (field) => [
    field.id,
    field.value,
  ]);
  await post('/api/accounts', {
    workspace_id: state.workspace_id,
    name: $('new-account-name').value.trim(),
    kind: $('new-account-kind').value,
    opening_paise: readPaise($('new-account-opening').value),
    verified: $('new-account-verified').checked,
  });
  $('account-form').reset();
  openingLabel();
  await refreshSaved(selection());
  for (const [id, value] of draft) {
    $(id).value = value;
    if (id === 'event-kind') refreshEventFields();
    if (id === 'event-account') setTargets();
    if (id === 'event-related') selectRelated();
  }
  showAvailable();
  flash('Account added.');
});
bindForm('event-form', saveEntry);
function changeKind(kind) {
  if ($('event-amount').readOnly) $('event-amount').value = '';
  $('event-kind').value = kind;
  refreshEventFields();
}
$('event-kind').addEventListener('change', () => changeKind($('event-kind').value));
for (const button of document.querySelectorAll('[data-kind]'))
  button.addEventListener('click', () => {
    if (button.dataset.kind !== $('event-kind').value) changeKind(button.dataset.kind);
    $('event-amount').focus();
  });
$('event-related').addEventListener('change', selectRelated);
$('event-advance').addEventListener('change', showAvailable);
$('event-account').addEventListener('change', setTargets);
$('event-agreement').addEventListener('change', () => {
  const agreement = state.agreements.find((x) => x.id === Number($('event-agreement').value));
  if (agreement?.party && !$('event-party').value) $('event-party').value = agreement.party;
});
$('use-amount').addEventListener('click', () => {
  $('event-amount').value = decimal(availableAmount());
  $('event-amount').select();
});
$('clear-entry').addEventListener('click', () => {
  if (discardOK()) resetEntry();
});
for (const button of document.querySelectorAll('[data-view],[data-go]'))
  button.addEventListener('click', () => {
    const name = button.dataset.view || button.dataset.go;
    if (name === 'activity') setActivity();
    showView(name);
  });
$('open-link').addEventListener('click', () => {
  setActivity(true);
  showView('activity');
});
$('overdue').addEventListener('click', () => {
  setActivity(true, 'Overdue');
  showView('activity');
});
$('transactions-tab').addEventListener('click', () => setActivity(false));
$('items-tab').addEventListener('click', () => setActivity(true));
$('clear-search').addEventListener('click', () => setActivity(showingOpen));
$('search').addEventListener('input', renderActivity);
$('type-filter').addEventListener('change', renderActivity);
$('workspace-select').addEventListener('change', () =>
  run(() => changeScope({ workspace_id: $('workspace-select').value })),
);
$('project-select').addEventListener('change', () =>
  run(() => changeScope({ ...selection(), project_id: $('project-select').value })),
);
for (const id of ['start-date', 'end-date'])
  $(id).addEventListener('input', () => {
    $('period').value = 'custom';
    updateDateHint();
  });
$('period').addEventListener('change', () => {
  const period = $('period').value;
  if (period === 'custom') {
    $('start-date').focus();
    return;
  }
  run(() => changeScope({ ...selection(), start: periodStart(period), end: today() }));
});
bindForm('filters', async () => {
  const start = $('start-date').value,
    end = $('end-date').value;
  if (start > end) throw new Error('Choose a start date on or before the end date.');
  await changeScope({ ...selection(), start, end });
});
async function download(path) {
  const response = await fetch('/api/' + path);
  if (!response.ok) {
    if (response.status === 401) await session();
    throw new Error((await response.json()).error || 'Download failed. Try again.');
  }
  const blob = await response.blob(),
    link = el('a');
  link.download = response.headers.get('Content-Disposition').match(/filename="([^"]+)"/)[1];
  link.href = URL.createObjectURL(blob);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  flash('Download started. Check your browser downloads.');
}
$('export-button').addEventListener('click', () =>
  run(async () => {
    const scope = projectName(state.project_id) || 'the entire business';
    if (
      confirm(
        `Download ${ws().name} · ${scope} from ${dateLabel(state.start)} through ${dateLabel(state.end)}? ${$('report-note').textContent}`,
      )
    )
      await download('export?' + queryFor(selection()));
  }),
);
$('backup-button').addEventListener('click', () =>
  run(async () => {
    if (confirm('Download a private backup of all workspaces and the owner sign-in? Keep this file secure.'))
      await download('backup');
  }),
);
run(session);
