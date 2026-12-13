// Applied before first paint so there is no light/dark flash. Default: dark.
(function () {
  var theme = 'dark';
  try { theme = localStorage.getItem('briefy-theme') || 'dark'; } catch (e) {}
  if (theme !== 'light' && theme !== 'dark') theme = 'dark';
  document.documentElement.setAttribute('data-theme', theme);
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', theme === 'dark' ? '#000000' : '#ffffff');
})();
