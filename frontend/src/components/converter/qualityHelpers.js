/** File name of the image-based companion copy written next to a PDF -> Word result. */
export const EXACT_LAYOUT_SUFFIX = ' (exact layout).docx';

export function isExactLayoutName(name) {
  return typeof name === 'string' && name.toLowerCase().endsWith(EXACT_LAYOUT_SUFFIX);
}
