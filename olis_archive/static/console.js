// Keep the native disclosure usable with or without JavaScript.
const account = document.querySelector('.user-menu');
if (account) {
  document.addEventListener('click', event => {
    if (!account.contains(event.target)) account.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && account.open) {
      account.open = false;
      account.querySelector('summary').focus();
    }
  });
}
