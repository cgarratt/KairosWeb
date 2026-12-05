(() => {
  'use strict';
  const money = new Intl.NumberFormat('es-PE', {minimumFractionDigits:2, maximumFractionDigits:2});
  const units = new Intl.NumberFormat('es-PE', {minimumFractionDigits:0, maximumFractionDigits:8});
  function percentageSum(fields) {
    let total = 0;
    for (const field of fields) {
      if (!/^[0-9]{1,3}$/.test(field.value) || Number(field.value) > 100) return null;
      total += Number(field.value);
    }
    return total;
  }
  function amountFor(base, percent, price, selling) {
    const allocation=base*percent/100;
    return {allocation, value:selling ? allocation*price : allocation};
  }
  for (const panel of document.querySelectorAll('[data-editor]')) {
    const fields=[...panel.querySelectorAll('[data-pct]')];
    const apply=panel.querySelector('[data-apply]');
    const status=panel.querySelector('[data-status]');
    const save=panel.querySelector('[data-save]');
    const saveStatus=panel.querySelector('[data-save-status]');
    let saving=false;
    const base=panel.dataset.base === '' ? null : Number(panel.dataset.base);
    const selling=panel.dataset.side==='sell';

    function validate() {
      const sum=percentageSum(fields);
      apply.disabled=sum!==100 || saving;
      if (save) {
        const unchanged=panel.dataset.saved==='true' &&
          fields.every(field=>Number(field.value)===Number(field.defaultValue));
        save.disabled=apply.disabled || unchanged;
      }
      status.dataset.invalid=String(apply.disabled);
      status.textContent=sum===null?'Completa cada porcentaje con un número entero de 0 a 100.':
        'Total de la columna: '+units.format(sum)+' %.'+(apply.disabled?' Debe sumar 100 % para aplicar.':' Listo para aplicar.');
      return !apply.disabled;
    }
    function updateAmounts() {
      if (base === null) {
        status.textContent='Reparto aplicado · 100 %. Base de asignación no disponible.';
        return;
      }
      let total=0;
      let hasUnpricedAllocation=false;
      for (const field of fields) {
        const row=field.closest('tr');
        const unpriced=row.dataset.price==='' && Number(field.value)>0;
        const amounts=amountFor(base, Number(field.value), Number(row.dataset.price), selling);
        if (selling) row.querySelector('[data-qty]').textContent=unpriced?'N/D':units.format(amounts.allocation);
        row.querySelector('[data-value]').textContent=unpriced?'N/D':money.format(amounts.value);
        if (unpriced) hasUnpricedAllocation=true;
        else total+=amounts.value;
      }
      panel.querySelector('[data-total-value]').textContent=hasUnpricedAllocation?'N/D':money.format(total);
      status.textContent=hasUnpricedAllocation?'Reparto aplicado · Hay niveles con porcentaje y sin precio objetivo.':
        'Reparto aplicado · 100 %.';
    }
    for (const field of fields) {
      field.hidden=false;
      field.disabled=false;
      field.previousElementSibling.hidden=true;
      field.addEventListener('beforeinput', event => {
        if (event.data && /[^0-9]/.test(event.data)) event.preventDefault();
      });
      field.addEventListener('paste', event => {
        if (!/^[0-9]{1,3}$/.test(event.clipboardData.getData('text'))) event.preventDefault();
      });
      field.addEventListener('input', () => {
        if (!/^[0-9]*$/.test(field.value)) {
          field.value = field.dataset.lastDigits ?? field.defaultValue;
        }
        field.dataset.lastDigits = field.value;
        validate();
      });
    }
    panel.querySelector('[data-controls]').hidden=false;
    apply.addEventListener('click',()=>{if(validate())updateAmounts();});
    panel.querySelector('[data-reset]').addEventListener('click',()=>{
      for (const field of fields) {
        field.value = field.defaultValue;
        field.dataset.lastDigits = field.value;
      }
      if (saveStatus) saveStatus.textContent='';
      if(validate())updateAmounts();
    });
    if (save) save.addEventListener('click', async () => {
      if (!validate() || save.disabled) return;
      const percentages=fields.map(field=>Number(field.value));
      const reset=panel.querySelector('[data-reset]');
      saving=true;
      reset.disabled=true;
      fields.forEach(field=>{field.disabled=true;});
      validate();
      saveStatus.textContent='Guardando y verificando en el Master…';
      let message;
      let saved=false;
      try {
        const response=await fetch(panel.dataset.saveUrl,{
          method:'POST',
          headers:{'Content-Type':'application/json','X-Kairos-Csrf':panel.dataset.csrf},
          body:JSON.stringify({token:panel.dataset.token,side:selling?'SELL':'BUY',
            expected_snapshot_id:panel.dataset.snapshot,percentages})
        });
        const result=await response.json();
        if (!response.ok || result.status!=='OK') {
          message=result.reason || 'El Master no confirmó el guardado. Recarga Órdenes.';
        } else {
          panel.dataset.snapshot=result.snapshot_id;
          panel.dataset.saved='true';
          fields.forEach((field,index)=>{field.defaultValue=String(percentages[index]);});
          panel.closest('.orders-fibonacci').querySelector('[data-allocation-source]').textContent=
            'Reparto del token guardado en el Master';
          saved=true;
          message='Reparto guardado en el Master.';
        }
      } catch {
        message='No se pudo verificar el guardado. Recarga Órdenes antes de volver a guardar.';
      } finally {
        saving=false;
        reset.disabled=false;
        fields.forEach(field=>{field.disabled=false;});
        if (validate() && saved) updateAmounts();
        saveStatus.textContent=message;
      }
    });
    validate();
  }
})();
