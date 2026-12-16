// Groups one boat's FAQ records under their headings, for the museum page and
// the ?boat= view of faqs.html.  Both pages call this one function so the two
// can never show a boat's records in different groups or a different order.
//
// Rules (Irving, 15 December 2026):
//   - a heading is optional, one per record;
//   - headings that differ only in capitals or spacing are the same heading,
//     shown as written on the record with the lowest display order;
//   - headings are ordered by the lowest display order among their records
//     (record number where there is none);
//   - records without a heading come last, under "Other questions";
//   - when no record has a heading the caller shows its list as before.
(function () {
  const OTHER = 'Other questions';

  function headingKey(heading) {
    return String(heading || '').trim().replace(/\s+/g, ' ').toLowerCase();
  }

  function orderOf(faq) {
    const n = parseInt(faq && faq.display_order, 10);
    return Number.isNaN(n) ? Infinity : n;
  }

  // Records without a display order (most of Pampanito's) fall back to
  // their record number, which is the order they were written in.
  function idNumber(faq) {
    const m = String((faq && faq.id) || '').match(/(\d+)$/);
    return m ? parseInt(m[1], 10) : Infinity;
  }

  function byDisplayOrder(a, b) {
    const av = orderOf(a), bv = orderOf(b);
    if (av !== bv) return av < bv ? -1 : 1;
    const ai = idNumber(a), bi = idNumber(b);
    if (ai !== bi) return ai < bi ? -1 : 1;
    return 0;
  }

  // Returns null when no record has a heading; otherwise a list of
  // { heading, faqs } in display order, with "Other questions" last.
  function group(faqs) {
    const list = (faqs || []).slice().sort(byDisplayOrder);
    if (!list.some(f => headingKey(f.heading))) return null;
    const groups = new Map();
    const other = [];
    list.forEach(f => {
      const key = headingKey(f.heading);
      if (!key) { other.push(f); return; }
      if (!groups.has(key)) {
        groups.set(key, {
          heading: String(f.heading).trim().replace(/\s+/g, ' '),
          first: f,
          faqs: [],
        });
      }
      groups.get(key).faqs.push(f);
    });
    const out = Array.from(groups.values())
      .sort((a, b) => byDisplayOrder(a.first, b.first))
      .map(g => ({ heading: g.heading, faqs: g.faqs }));
    if (other.length) out.push({ heading: OTHER, faqs: other });
    return out;
  }

  window.FaqHeadings = { group, headingKey, OTHER };
})();
