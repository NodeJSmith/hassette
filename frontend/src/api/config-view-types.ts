/**
 * Shapes of the config-view API payload ({config_schema, config_values}) returned by
 * /api/config and /api/apps/{key}/config. These describe server response data, so they
 * live in the api layer.
 */

export type ConfigRecord = Record<string, unknown>;

/** Subset of JSON Schema node we consume. Kept intentionally loose — unknown fields pass through. */
export interface SchemaNode {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  writeOnly?: boolean;
  format?: string;
  enum?: unknown[];
  properties?: Record<string, SchemaNode>;
  anyOf?: SchemaNode[];
  items?: SchemaNode;
  ui?: UiHints;
  [key: string]: unknown;
}

/** Presentation-metadata namespace set via json_schema_extra on Pydantic fields/models. */
export interface UiHints {
  label?: string;
  order?: number;
  /** The part of Hassette a setting belongs to (`HASSETTE_PARTS`). */
  group?: string;
  /** What follows a number: "seconds", "days", "MB" or "ms". */
  unit?: string;
  /** Stands for an empty value. */
  unset?: string;
  /** The official name of the setting this one takes its value from until someone sets it. */
  follows?: string;
}
