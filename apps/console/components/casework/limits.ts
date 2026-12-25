/** Refuses a text that is too long in words, because a field with a maxLength cuts a pasted one off in silence. */
export function tooLong(text: string, most: number): string | null {
  const length = [...text].length;
  if (length <= most) return null;
  return `This has ${length.toLocaleString("en-IN")} characters. At most ${most.toLocaleString("en-IN")} fit.`;
}
