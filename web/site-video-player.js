/**
 * Click-to-load YouTube player.
 *
 * Until the visitor presses play, the page shows a thumbnail and a button and
 * asks YouTube for nothing but that image.  Pressing play swaps in the
 * youtube-nocookie.com player.
 *
 * Load after site-videos.js, at the end of <body>.  In the page:
 *
 *   <div data-site-video="underHood" data-note="For developers: ..."></div>
 *     an entry in SITE_VIDEOS; removed if the entry has no video
 *   <div data-video-id="..." data-video-title="..." data-video-length="..."></div>
 *     any other YouTube video
 *   <section data-site-video-group hidden>
 *     shown only if at least one player inside it has a video
 */
(() => {
  const ID = /^[A-Za-z0-9_-]{11}$/;

  const CSS = `
    .sv { margin: 0; min-width: 0; }
    .sv-frame { position: relative; aspect-ratio: 16 / 9; border-radius: 12px; overflow: hidden; background: #000; }
    .sv-frame iframe { position: absolute; inset: 0; width: 100%; height: 100%; border: 0; }
    .sv-play { position: absolute; inset: 0; width: 100%; height: 100%; padding: 0; border: 0;
      border-radius: inherit; background: #000; cursor: pointer; }
    .sv-play img { width: 100%; height: 100%; object-fit: cover; display: block; opacity: 0.85; transition: opacity 0.15s ease; }
    .sv-play:hover img, .sv-play:focus-visible img { opacity: 1; }
    .sv-play:focus-visible { outline: 3px solid #ffc107; outline-offset: -3px; }
    .sv-icon { position: absolute; left: 50%; top: 50%; width: 60px; height: 60px; margin: -30px 0 0 -30px;
      border-radius: 50%; background: #ffc107; color: #13284d; display: grid; place-items: center;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.45); }
    .sv-icon svg { width: 26px; height: 26px; margin-left: 4px; fill: currentColor; }
    .sv figcaption { margin-top: 10px; line-height: 1.45; }
    .sv-title { display: block; font-weight: 700; color: #fff; }
    .sv-length { font-weight: 400; opacity: 0.75; white-space: nowrap; }
    .sv-note { display: block; margin-top: 4px; font-size: 0.93rem; opacity: 0.85; }
    @media (prefers-reduced-motion: reduce) { .sv-play img { transition: none; } }
  `;

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };

  const hasId = v => !!v && ID.test(v.id || '');
  const hasUrl = v => !!v && /^https:\/\//i.test(v.url || '');
  const has = v => hasId(v) || hasUrl(v);

  function iframe(video) {
    const frame = el('iframe');
    frame.title = video.title || 'Video';
    frame.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture';
    frame.allowFullscreen = true;
    // YouTube refuses to play an embed that sends no referrer.
    frame.referrerPolicy = 'strict-origin-when-cross-origin';
    frame.src = `https://www.youtube-nocookie.com/embed/${video.id}?autoplay=1&rel=0`;
    return frame;
  }

  function thumbnailButton(video) {
    const button = el('button', 'sv-play');
    button.type = 'button';
    button.setAttribute('aria-label', `Play: ${video.title}`);
    const img = el('img');
    img.loading = 'lazy';  // before src, or the image is fetched at once
    img.alt = '';
    img.src = `https://i.ytimg.com/vi/${video.id}/hqdefault.jpg`;
    const icon = el('span', 'sv-icon');
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = '<svg viewBox="0 0 16 16"><path d="M3 1.5v13l11-6.5z"/></svg>';
    button.append(img, icon);
    return button;
  }

  function figure(video, note) {
    const fig = el('figure', 'sv');
    const caption = el('figcaption');
    const title = el('span', 'sv-title', video.title);
    if (video.length) title.append(el('span', 'sv-length', ` · ${video.length}`));
    if (hasId(video)) {
      const frame = el('div', 'sv-frame');
      const button = thumbnailButton(video);
      button.addEventListener('click', () => {
        const player = iframe(video);
        frame.replaceChildren(player);
        player.focus();
      });
      frame.append(button);
      fig.append(frame);
      caption.append(title);
    } else {
      const link = el('a', '', 'Watch the film (opens in a new tab)');
      link.href = video.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      caption.append(title, link);
    }
    if (note) caption.append(el('span', 'sv-note', note));
    fig.append(caption);
    return fig;
  }

  const videos = window.SITE_VIDEOS || {};
  document.head.append(el('style', '', CSS));

  document.querySelectorAll('[data-site-video]').forEach(slot => {
    const video = videos[slot.dataset.siteVideo];
    if (has(video)) slot.replaceWith(figure(video, slot.dataset.note));
    else slot.remove();
  });

  document.querySelectorAll('[data-video-id]').forEach(slot => {
    const video = { id: slot.dataset.videoId, title: slot.dataset.videoTitle, length: slot.dataset.videoLength };
    if (hasId(video)) slot.replaceWith(figure(video, slot.dataset.note));
  });

  document.querySelectorAll('[data-site-video-group]').forEach(group => {
    group.hidden = !group.querySelector('.sv');
  });

  window.SiteVideoPlayer = { has, hasId, iframe };
})();
