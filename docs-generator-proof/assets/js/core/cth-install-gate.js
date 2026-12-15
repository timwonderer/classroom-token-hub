// The suspended handbook opens only after the reader confirms it is a record (cth-install-suspended.html).
document.addEventListener('DOMContentLoaded', () => {
  const dialog = document.querySelector('.cth-gate-dialog');
  if (!dialog) return;
  document.querySelector('[data-cth-gate]').addEventListener('click', event => {
    event.preventDefault();
    dialog.showModal();
  });
  dialog.addEventListener('close', () => {
    if (dialog.returnValue === 'continue') location.hash = 'handbook';
  });
});
