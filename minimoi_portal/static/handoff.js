(() => {
  const steps = [...document.querySelectorAll('[data-index]')];
  const cards = [...document.querySelectorAll('article')];
  const prev = document.querySelector('#prev');
  const next = document.querySelector('#next');
  let current;
  function show(index) {
    current = index;
    steps.forEach((step, i) => {
      if (i === index) step.setAttribute('aria-current', 'step');
      else step.removeAttribute('aria-current');
      cards[i].hidden = i !== index;
    });
    prev.disabled = current === 0;
    next.disabled = current === steps.length - 1;
  }
  function select(i) {
    show(i);
    history.replaceState(null, '', steps[i].hash);
    if (matchMedia('(max-width: 740px)').matches)
      document.querySelector('.reader').scrollIntoView({block: 'nearest'});
  }
  steps.forEach((step, i) => step.addEventListener('click', event => {
    event.preventDefault();
    select(i);
  }));
  prev.onclick = () => select(current - 1);
  next.onclick = () => select(current + 1);
  const initial = steps.findIndex(step => step.hash === location.hash);
  show(initial < 0 ? 2 : initial);
  document.querySelector('.controls').hidden = false;
})();
