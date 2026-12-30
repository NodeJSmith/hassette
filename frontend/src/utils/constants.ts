export const STATUS_SHAPE_SIZE = 10;
export const DETAIL_FETCH_LIMIT = 50;
// Shared default size (px) for small inline SVG glyphs (FilterIcon, StatusShape)
// used in table-header contexts.
export const SMALL_ICON_SIZE = 12;
// Status shape scaled to sit alongside heading-sized text (h1/h2).
export const HEADING_STATUS_SHAPE_SIZE = 14;

// The StatusShape sizes below are named for the role they play, not the pixel value they
// happen to hold. Some coincide numerically today; they are still separate names so that
// retuning one context cannot silently drag an unrelated one with it. Pick by the role being
// rendered, never by matching a number.
//
// Status shape scaled to sit inline inside a badge/pill. Deliberately smaller than the
// standalone STATUS_SHAPE_SIZE above, which is sized for table cells and list rows.
export const BADGE_STATUS_SHAPE_SIZE = 8;
// Root of the published Hassette documentation site.
export const DOCS_URL = "https://hassette.readthedocs.io";
