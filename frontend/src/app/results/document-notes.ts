// The notes about documents whose figures are not in the results. The Analysis tab and the
// Knowledge graph tab share them, so both say the same thing.

/** The note about documents that are still being read, or '' when there are none. */
export function processingText(count: number) {
  if (count === 0) {
    return '';
  }
  if (count === 1) {
    return '1 document still processing. Its figures are not included yet.';
  }
  return `${count} documents still processing. Their figures are not included yet.`;
}

/** The note about documents that failed, or '' when there are none. */
export function failedText(count: number) {
  if (count === 0) {
    return '';
  }
  if (count === 1) {
    return '1 document could not be processed and is not included.';
  }
  return `${count} documents could not be processed and are not included.`;
}
