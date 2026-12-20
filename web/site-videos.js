/**
 * Videos about the site itself, used by welcome.html, about.html and
 * for-museums.html.  This is the only place their IDs are kept.
 *
 * id      the YouTube video ID.  Leave it empty until the video is public: an
 *         empty entry renders nothing at all.
 * url     film only: a link to the post, used if there is no YouTube ID.
 * length  shown beside the title, as m:ss.
 *
 * These are not submarine videos.  Keep them out of the video catalog
 * (videos.jsonl), which feeds the Videos page, museum pages and FAQ answers.
 * Anthropic's film is embedded or linked only, never re-uploaded (its request).
 */
window.SITE_VIDEOS = {
  intro:     { id: '', title: 'Welcome to submarinedocent.org', length: '' },
  film:      { id: 'uw9atnMi6oE', url: '', title: 'Featured in a film by Anthropic', length: '1:38' },
  behind:    { id: '', title: 'Behind the scenes: how this site was built', length: '' },
  underHood: { id: 'C_NbNT5R0xw', title: 'Under the Hood: the workflow', length: '8:24' },
};
