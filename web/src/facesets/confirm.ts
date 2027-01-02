/** Whether a click may confirm a deletion. The first click of "Delete" swaps in "Delete for good" under the pointer,
 * so the second click of a double-click would confirm it without asking. Such a click has `detail` 2 or more; a single
 * click has 1, and a keyboard activation has 0. Only those two confirm. */
export const isConfirmingClick = (detail: number) => detail < 2;
