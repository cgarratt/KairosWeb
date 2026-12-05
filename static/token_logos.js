(() => {
  const logos = {
    BTC: 'bitcoin-btc', ETH: 'ethereum-eth', SOL: 'solana-sol', LINK: 'chainlink-link',
    HYPE: 'hyperliquid-hype', HBAR: 'hedera-hbar', SUI: 'sui-sui', ONDO: 'ondo-finance-ondo',
    PUMP: 'pump-fun-pump', PUMPFUN: 'pump-fun-pump', PLUME: 'plume-plume',
    PEPE: 'pepe-pepe', VIRTUAL: 'virtual-protocol-virtual', USDT: 'tether-usdt',
    USDC: 'usd-coin-usdc',
  };
  const assetBase = document.currentScript.src;
  const asset = (slug) => new URL(`token-logos/${slug}-logo.png`, assetBase).href;
  const logoFor = (value) => {
    const code = value.trim().toUpperCase();
    return Object.hasOwn(logos, code) ? logos[code] : null;
  };
  const symbols = new RegExp(`\\b(${Object.keys(logos).join('|')})\\b`, 'g');
  const excluded = 'script, style, template, noscript, textarea, select, svg, canvas, pre, code, [contenteditable], .coin-tag, .port-coin, .history-token, .settings-token-identity, .token-with-logo';

  function decorateText(node) {
    const parent = node.parentElement;
    if (!parent || parent.closest(excluded)) return;

    let offset = 0;
    const fragment = document.createDocumentFragment();
    for (const match of node.data.matchAll(symbols)) {
      const symbol = match[0];
      const label = document.createElement('span');
      label.className = 'token-with-logo';
      const image = document.createElement('img');
      image.src = asset(logos[symbol]);
      image.alt = '';
      image.loading = 'lazy';
      image.width = 16;
      image.height = 16;
      fragment.append(node.data.slice(offset, match.index));
      label.append(image, symbol);
      fragment.append(label);
      offset = match.index + symbol.length;
    }
    if (!offset) return;
    fragment.append(node.data.slice(offset));
    node.replaceWith(fragment);
  }

  function updateSelect(select) {
    if (!select.classList.contains('token-select')) return;
    const slug = logoFor(select.value);
    if (!slug) {
      select.style.removeProperty('--selected-token-logo');
      select.classList.remove('token-select-current');
      return;
    }
    select.style.setProperty('--selected-token-logo', `url("${asset(slug)}")`);
    select.classList.add('token-select-current');
  }

  function decorateSelect(select) {
    let hasToken = false;
    for (const option of select.options) {
      const slug = logoFor(option.value);
      if (!slug) continue;
      option.classList.add('token-select-option');
      option.style.setProperty('--option-token-logo', `url("${asset(slug)}")`);
      hasToken = true;
    }
    select.classList.toggle('token-select', hasToken);
    if (hasToken) updateSelect(select);
    else select.classList.remove('token-select-current');
  }

  function scan(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      const select = node.parentElement?.closest('select');
      if (select) decorateSelect(select);
      else decorateText(node);
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const select = node.closest('select');
    if (select) {
      decorateSelect(select);
      return;
    }
    if (node.closest(excluded)) return;
    node.querySelectorAll('select').forEach(decorateSelect);
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode);
    texts.forEach(decorateText);
  }

  scan(document.body);
  document.addEventListener('change', event => {
    if (event.target instanceof HTMLSelectElement) updateSelect(event.target);
  });
  new MutationObserver(records => {
    const roots = new Set();
    for (const record of records) {
      const target = record.target.parentElement?.closest('select') ||
        (record.target instanceof HTMLSelectElement ? record.target : null);
      if (target) roots.add(target);
      else if (record.type === 'characterData') roots.add(record.target);
      else record.addedNodes.forEach(node => roots.add(node));
    }
    for (const node of roots) {
      if (node.isConnected) scan(node);
    }
  }).observe(document.body, {childList: true, characterData: true, subtree: true});
})();
