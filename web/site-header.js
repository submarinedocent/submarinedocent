/**
 * SiteHeader — shared page header for subdocent pages.
 *
 * Usage:
 *   SiteHeader.render({
 *     title:    'Submarine Museums',          // hero h1
 *     subtitle: 'Preserved submarines…',     // hero subtitle paragraph
 *     feedback: 'Know of a museum to add?',  // optional custom feedback prompt (sentence before the link)
 *     hero:     false,                       // optional: banner and nav only, for a page with its own title bar
 *   });
 *
 * Call this before </body>. The function inserts the disclaimer, nav, and
 * hero at the top of <body>, before whatever content is already there.
 */
const SiteHeader = (() => {
  const BRAND_HREF  = '/web/faqs.html';
  const BRAND_TEXT  = 'Home';
  const ASK_HREF    = '/web/askthedocent.html';
  const ABOUT_HREF  = '/web/about.html';
  const INVOLVED_HREF = '/web/get-involved.html';
  const FEEDBACK_HREF = '/web/contact.html';
  const DEFAULT_FEEDBACK = 'Can\'t find what you\'re looking for? Have corrections or suggestions?';
  // Softened for the film launch (1 Dec 2026); the link goes to the visitor
  // contact form, not feedback.html, which is an admin page.
  const WARNING_TEXT = '<strong>New and growing.</strong> Some answers are still being checked. ' +
    `<a href="${FEEDBACK_HREF}">Tell us what you'd like to ask.</a>`;

  function render(options = {}) {
    const {
      title    = '',
      subtitle = '',
      feedback = DEFAULT_FEEDBACK,
      hero     = true,
    } = options;

    // The Ask the Docent page keeps its own compact title bar so the
    // microphone stays near the top of a phone screen (30 Nov 2026).
    const heroHtml = !hero ? '' : `
      <div id="site-hero">
        <h1>${title}</h1>
        ${subtitle ? `<p class="site-hero-subtitle">${subtitle}</p>` : ''}
        <div class="site-feedback-banner">
          💡 <strong>Help us improve!</strong> ${feedback}
          <a href="${FEEDBACK_HREF}">Share your feedback</a> to help us make this resource better.
        </div>
      </div>`;

    const html = `
      <div class="site-warning">${WARNING_TEXT}</div>
      <nav id="topnav">
        <a class="topnav-brand" href="${BRAND_HREF}">${BRAND_TEXT}</a>
        <div class="topnav-links">
          <a href="${ASK_HREF}">Ask the Docent</a>
          <a href="${ABOUT_HREF}">About</a>
          <a href="${INVOLVED_HREF}">Get Involved</a>
        </div>
      </nav>${heroHtml}
    `;

    const wrapper = document.createElement('div');
    wrapper.innerHTML = html;
    document.body.insertBefore(wrapper, document.body.firstChild);
    museumHost(wrapper.querySelector('#topnav'));
  }

  // On a museum's own hostname (cobia.submarinedocent.org, say) the boat's
  // name replaces Home and leads to /, the boat's page; Ask the Docent, FAQs
  // and About stay.  The server says whether this host is a museum's; the
  // answer is kept for the browser session, so most pages ask once.
  const HOST_KEY = 'sdMuseumHost:' + location.host;

  function brandAsMuseum(nav, museum) {
    if (!nav || !museum || !museum.name) return;
    const brand = nav.querySelector('.topnav-brand');
    brand.textContent = museum.name;
    brand.href = '/';
    const links = nav.querySelector('.topnav-links');
    links.innerHTML = '';
    [['Ask the Docent', ASK_HREF], ['FAQs', BRAND_HREF], ['About', ABOUT_HREF]].forEach(([text, href]) => {
      const a = document.createElement('a');
      a.href = href;
      a.textContent = text;
      links.appendChild(a);
    });
  }

  function museumHost(nav) {
    let cached = null;
    try { cached = sessionStorage.getItem(HOST_KEY); } catch (e) { /* storage blocked */ }
    if (cached !== null) {
      if (cached) { try { brandAsMuseum(nav, JSON.parse(cached)); } catch (e) { /* stale entry */ } }
      return;
    }
    fetch('/api/museums/by-host').then(r => (r.ok ? r.json() : null)).then(data => {
      const museum = data && data.museum_id ? data : null;
      try { sessionStorage.setItem(HOST_KEY, museum ? JSON.stringify(museum) : ''); } catch (e) { /* storage blocked */ }
      if (museum) brandAsMuseum(nav, museum);
    }).catch(() => { /* the main site's header stays */ });
  }

  return { render };
})();
