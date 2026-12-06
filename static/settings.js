(() => {
  const textarea = document.getElementById('categories');
  const manager = document.getElementById('category-manager');
  const categoriesLabel = document.getElementById('categories-label');
  const list = document.getElementById('category-list');
  const empty = document.getElementById('category-empty');
  const add = document.getElementById('category-add');
  const editor = document.getElementById('category-editor');
  const nameInput = document.getElementById('category-name');
  const apply = document.getElementById('category-apply');
  const cancel = document.getElementById('category-cancel');
  const error = document.getElementById('category-error');
  const form = textarea.form;
  let categories = textarea.value.split(/\r?\n/).map(name => name.trim()).filter(Boolean);
  let editingIndex = null;

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function closeEditor() {
    editor.hidden = true;
    nameInput.required = false;
    nameInput.setCustomValidity('');
    add.disabled = false;
    list.querySelectorAll('button').forEach(button => { button.disabled = false; });
    editingIndex = null;
  }

  function render() {
    textarea.value = categories.join('\n');
    list.replaceChildren();
    empty.hidden = categories.length > 0;
    categories.forEach((name, index) => {
      const item = document.createElement('li');
      item.className = 'category-item';
      const label = document.createElement('span');
      label.className = 'category-name';
      label.textContent = name;
      const actions = document.createElement('div');
      actions.className = 'category-actions';
      const edit = document.createElement('button');
      edit.type = 'button';
      edit.className = 'btn-edit';
      edit.textContent = '✎ Edit';
      edit.setAttribute('aria-label', `Edit ${name}`);
      edit.addEventListener('click', () => openEditor(index));
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'btn-delete';
      remove.textContent = '✕ Delete';
      remove.setAttribute('aria-label', `Delete ${name}`);
      remove.addEventListener('click', () => {
        if (confirm(`Delete "${name}"?`)) {
          categories.splice(index, 1);
          closeEditor();
          showError('');
          render();
          add.focus();
        }
      });
      actions.append(edit, remove);
      item.append(label, actions);
      list.append(item);
    });
  }

  function openEditor(index) {
    editingIndex = index;
    nameInput.value = index === null ? '' : categories[index];
    nameInput.setCustomValidity('');
    nameInput.required = true;
    editor.hidden = false;
    add.disabled = true;
    list.querySelectorAll('button').forEach(button => { button.disabled = true; });
    showError('');
    nameInput.focus();
  }

  function saveCategory() {
    const name = nameInput.value.trim();
    if (!name) {
      nameInput.setCustomValidity('Enter a category name.');
    } else if (categories.some((category, index) => category === name && index !== editingIndex)) {
      nameInput.setCustomValidity('Categories must be unique.');
    } else {
      nameInput.setCustomValidity('');
    }
    if (!nameInput.reportValidity()) return false;
    if (editingIndex === null) categories.push(name);
    else categories[editingIndex] = name;
    closeEditor();
    showError('');
    render();
    add.focus();
    return true;
  }

  add.addEventListener('click', () => openEditor(null));
  apply.addEventListener('click', saveCategory);
  cancel.addEventListener('click', () => {
    closeEditor();
    add.focus();
  });
  nameInput.addEventListener('input', () => nameInput.setCustomValidity(''));
  nameInput.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      saveCategory();
    }
  });
  form.addEventListener('submit', event => {
    if (!editor.hidden && !saveCategory()) {
      event.preventDefault();
    } else if (!categories.length) {
      event.preventDefault();
      showError('Enter at least one category.');
      add.focus();
    }
  });

  render();
  textarea.required = false;
  textarea.hidden = true;
  categoriesLabel.removeAttribute('for');
  manager.hidden = false;
})();

(() => {
  const select = document.getElementById('base-currency');
  if (!select) return;
  const example = document.getElementById('base-example');
  const warning = document.getElementById('base-warning');
  const warningLimit = document.getElementById('base-warning-limit');
  const confirm = document.getElementById('confirm-base-change');

  function update() {
    const option = select.selectedOptions[0];
    example.textContent = option.dataset.example;
    warningLimit.textContent = option.dataset.limit;
    const changed = select.value !== select.dataset.saved;
    warning.hidden = !changed;
    confirm.required = changed;
    if (!changed) confirm.checked = false;
  }

  select.addEventListener('change', update);
  update();
})();

// Other currencies: one removable chip per currency, with checks as you type.
(() => {
  const field = document.getElementById('currencies');
  const manager = document.getElementById('currency-manager');
  if (!field || !manager) return;
  const label = document.getElementById('currencies-label');
  const chips = document.getElementById('currency-chips');
  const empty = document.getElementById('currency-empty');
  const input = document.getElementById('currency-new');
  const addButton = document.getElementById('currency-add');
  const error = document.getElementById('currency-new-error');
  const baseSelect = document.getElementById('base-currency');

  // Code -> name, from the list of currencies the app can get rates for.
  const known = new Map(
    [...document.querySelectorAll('#currency-options option')].map(option => [option.value, option.label])
  );
  let codes = field.value.toUpperCase().split(/[\s,]+/).filter(Boolean)
    .filter((code, index, all) => all.indexOf(code) === index);

  const base = () => (baseSelect ? baseSelect.value : '');
  const describe = code => (known.has(code) ? `${code} (${known.get(code)})` : code);

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
    input.setAttribute('aria-invalid', message ? 'true' : 'false');
  }

  // Accepts a code ("jpy") or a name ("yen", "Japanese Yen").
  function resolve(text) {
    const query = text.trim();
    if (known.has(query.toUpperCase())) return query.toUpperCase();
    const lower = query.toLowerCase();
    const exact = [...known].find(([, name]) => name.toLowerCase() === lower);
    if (exact) return exact[0];
    if (lower.length < 3) return null;
    const partial = [...known].filter(([, name]) => name.toLowerCase().includes(lower));
    return partial.length === 1 ? partial[0][0] : null;
  }

  // Returns the code to add, or null after showing why it can't be added.
  // While typing (final = false), short partial input isn't flagged yet.
  function check(final) {
    const text = input.value.trim();
    if (!text) { showError(''); return null; }
    const code = resolve(text);
    if (!code) {
      if (!final && text.length < 3) { showError(''); return null; }
      showError(/^[A-Za-z]{3}$/.test(text)
        ? `${text.toUpperCase()} isn't a currency the app can get exchange rates for. Pick one from the suggestions.`
        : `"${text}" doesn't match a supported currency. Type a 3-letter code like EUR, or pick from the suggestions.`);
      return null;
    }
    if (code === base()) {
      showError(`${describe(code)} is your budget currency, so it's always offered.`);
      return null;
    }
    if (codes.includes(code)) {
      showError(`${describe(code)} is already in the list.`);
      return null;
    }
    showError('');
    return code;
  }

  function render() {
    field.value = codes.join(', ');
    chips.replaceChildren();
    empty.hidden = codes.length > 0;
    codes.forEach((code, index) => {
      const item = document.createElement('li');
      item.className = 'currency-chip';
      const codeLabel = document.createElement('span');
      codeLabel.className = 'currency-chip-code';
      codeLabel.textContent = code;
      item.append(codeLabel);
      if (known.has(code)) {
        const name = document.createElement('span');
        name.className = 'currency-chip-name';
        name.textContent = known.get(code);
        item.append(name);
      }
      if (code === base()) {
        item.classList.add('is-base');
        const note = document.createElement('span');
        note.className = 'currency-chip-note';
        note.textContent = 'budget currency';
        item.append(note);
      }
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'currency-chip-remove';
      remove.textContent = '✕';
      remove.setAttribute('aria-label', `Remove ${describe(code)}`);
      remove.addEventListener('click', () => {
        codes.splice(index, 1);
        render();
        // Keep focus nearby: the next chip's remove button, else the add box.
        const buttons = chips.querySelectorAll('.currency-chip-remove');
        (buttons[index] || buttons[index - 1] || input).focus();
        check(false);
      });
      item.append(remove);
      chips.append(item);
    });
  }

  function add() {
    const code = check(true);
    if (!code) { input.focus(); return false; }
    codes.push(code);
    input.value = '';
    render();
    input.focus();
    return true;
  }

  input.addEventListener('input', () => check(false));
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ',') {
      event.preventDefault();
      add();
    }
  });
  addButton.addEventListener('click', add);
  if (baseSelect) baseSelect.addEventListener('change', () => { render(); check(false); });

  // Don't silently drop something typed but not added.
  field.form.addEventListener('submit', event => {
    if (input.value.trim() && !add()) event.preventDefault();
  });

  render();
  field.hidden = true;
  label.setAttribute('for', 'currency-new');
  manager.hidden = false;
})();
