(() => {
  'use strict';
  const money = new Intl.NumberFormat('es-PE', {minimumFractionDigits:2, maximumFractionDigits:2});
  const units = new Intl.NumberFormat('es-PE', {minimumFractionDigits:0, maximumFractionDigits:8});
  function percentageSum(fields) {
    let hundredths=0;
    for (const field of fields) {
      const n=field.valueAsNumber;
      if (!field.validity.valid || !Number.isFinite(n) || n<0 || n>100) return null;
      const scaled=n*100;
      const rounded=Math.round(scaled);
      if (Math.abs(scaled-rounded)>1e-7) return null;
      hundredths+=rounded;
    }
    return hundredths;
  }
  function amountFor(base, percent, price, selling) {
    const allocation=base*percent/100;
    return {allocation, value:selling ? allocation*price : allocation};
  }
  for (const panel of document.querySelectorAll('[data-editor]')) {
    const fields=[...panel.querySelectorAll('[data-pct]')];
    const apply=panel.querySelector('[data-apply]');
    const status=panel.querySelector('[data-status]');
    const base=panel.dataset.base === '' ? null : Number(panel.dataset.base);
    const selling=panel.dataset.side==='sell';

    function validate() {
      const sum=percentageSum(fields);
      apply.disabled=sum!==10000;
      status.dataset.invalid=String(apply.disabled);
      status.textContent=sum===null?'Completa cada porcentaje con un valor de 0 a 100 (hasta dos decimales).':
        'Total de la columna: '+units.format(sum/100)+' %.'+(apply.disabled?' Debe sumar 100 % para aplicar.':' Listo para aplicar.');
      return !apply.disabled;
    }
    function updateAmounts() {
      if (base === null) {
        status.textContent='Reparto aplicado · 100 %. Base de asignación no disponible.';
        return;
      }
      let total=0;
      for (const field of fields) {
        const row=field.closest('tr');
        const amounts=amountFor(base, field.valueAsNumber, Number(row.dataset.price), selling);
        if (selling) row.querySelector('[data-qty]').textContent=units.format(amounts.allocation);
        row.querySelector('[data-value]').textContent=money.format(amounts.value);
        total+=amounts.value;
      }
      panel.querySelector('[data-total-value]').textContent=money.format(total);
      status.textContent='Reparto aplicado · 100 %.';
    }
    for (const field of fields) {
      field.hidden=false;
      field.disabled=false;
      field.previousElementSibling.hidden=true;
      field.addEventListener('input',validate);
    }
    panel.querySelector('[data-controls]').hidden=false;
    apply.addEventListener('click',()=>{if(validate())updateAmounts();});
    panel.querySelector('[data-reset]').addEventListener('click',()=>{
      for(const field of fields)field.value=field.defaultValue;
      if(validate())updateAmounts();
    });
    validate();
  }
})();
