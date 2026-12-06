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
