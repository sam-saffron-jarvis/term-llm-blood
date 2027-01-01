/** The number key that picks a row, for the first nine rows while they are enabled. */
export const runtimeRowKey = (index: number, disabled?: boolean): number | undefined =>
  disabled || index > 8 ? undefined : index + 1;
