(() => {
  const select = document.getElementById('currency');
  const amount = document.getElementById('amount');
  const preview = document.getElementById('conversion-preview');
  if (!select || !amount || !preview) return;

  const form = select.form;
  const { base, rateUrl, savedCurrency, savedRate } = select.dataset;
  const baseFormat = JSON.parse(select.dataset.format);
  const STORAGE_KEY = 'budget.lastCurrency';
  const rates = new Map();

  // Data Entry starts on the currency used last time, if it is still offered.
  if (form.hasAttribute('data-remember-currency') && !document.querySelector('.form-error')) {
    let last = null;
    try { last = localStorage.getItem(STORAGE_KEY); } catch (e) { /* storage blocked */ }
    if (last && [...select.options].some(option => option.value === last)) {
      select.value = last;
    }
  }

  // Mirrors format_money in app.py, so the preview matches the saved amount.
  function formatMoney(value, fmt) {
    const fixed = Math.abs(value).toFixed(fmt.decimals);
    let [whole, fraction] = fixed.split('.');
    if (base === 'INR') {
      const tail = whole.slice(-3);
      let head = whole.slice(0, -3);
      const groups = [];
      while (head.length > 2) { groups.unshift(head.slice(-2)); head = head.slice(0, -2); }
      whole = [head, ...groups, tail].filter(Boolean).join(fmt.group);
    } else {
      whole = whole.replace(/\B(?=(\d{3})+(?!\d))/g, fmt.group);
    }
    const number = fraction ? whole + fmt.decimal + fraction : whole;
    const sign = value < 0 && Number(fixed) !== 0 ? '-' : '';
    return sign + fmt.pattern.replace('{s}', fmt.symbol).replace('{n}', number);
  }

  function formatRate(rate) {
    return Number(rate.toPrecision(6)).toString();
  }

  function getRate(currency) {
    if (currency === savedCurrency && savedRate) {
      return Promise.resolve({ rate: Number(savedRate), saved: true });
    }
    if (!rates.has(currency)) {
      const url = `${rateUrl}?currency=${encodeURIComponent(currency)}`;
      const request = fetch(url, { headers: { Accept: 'application/json' } })
        .then(response => response.json().then(body => {
          if (!response.ok) throw new Error(body.error || 'Rate unavailable');
          return body;
        }))
        .catch(error => { rates.delete(currency); throw error; });
      rates.set(currency, request);
    }
    return rates.get(currency);
  }

  let pending = 0;
  function update() {
    const currency = select.value;
    if (currency === base) {
      preview.hidden = true;
      return;
    }
    const ticket = ++pending;
    getRate(currency).then(({ rate, date, saved }) => {
      if (ticket !== pending) return;
      const value = Number(amount.value);
      const converted = value > 0
        ? `≈ ${formatMoney(value * rate, baseFormat)} ${base} · `
        : '';
      const source = saved ? 'saved rate' : (date ? `rate from ${date}` : 'latest rate');
      preview.textContent = `${converted}1 ${currency} = ${formatRate(rate)} ${base} (${source})`;
      preview.hidden = false;
    }).catch(() => {
      if (ticket !== pending) return;
      preview.textContent = 'Exchange rate unavailable right now. It will be looked up again when you save.';
      preview.hidden = false;
    });
  }

  select.addEventListener('change', update);
  amount.addEventListener('input', update);
  form.addEventListener('submit', () => {
    if (!form.hasAttribute('data-remember-currency')) return;
    try { localStorage.setItem(STORAGE_KEY, select.value); } catch (e) { /* storage blocked */ }
  });
  update();
})();
