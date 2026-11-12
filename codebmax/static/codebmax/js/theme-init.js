// Runs before first paint so the page doesn't flash the wrong theme.
(function () {
  // The terminal, Python and folder saving need HTTPS. Local addresses are exempt for development.
  var local = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
  if (location.protocol === 'http:' && !local) {
    location.replace('https:' + location.href.slice(5));
    return;
  }
  var theme;
  try {
    theme = localStorage.getItem('hero-theme');
  } catch (error) {
    theme = null;
  }
  if (theme !== 'light' && theme !== 'dark') {
    var prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    theme = prefersDark ? 'dark' : 'light';
  }
  document.documentElement.setAttribute('data-theme', theme);
})();
