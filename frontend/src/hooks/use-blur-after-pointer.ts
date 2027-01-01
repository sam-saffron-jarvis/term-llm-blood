import type { RefObject } from 'preact';
import { useEffect } from 'preact/hooks';

export function useBlurAfterPointer(
  container: RefObject<HTMLElement | null>,
  selector: string,
): void {
  // Keep focus restoration for keyboard navigation, but do not leave any matching button
  // focused after a pointer/touch interaction closes its surface.
  useEffect(() => {
    let blurFrame = 0;
    const blurFocusedAction = () => {
      cancelAnimationFrame(blurFrame);
      blurFrame = requestAnimationFrame(() => {
        const active = document.activeElement;
        if (
          active instanceof HTMLButtonElement &&
          container.current?.contains(active) &&
          active.matches(selector)
        )
          active.blur();
      });
    };
    const blurAfterPointerClick = (event: MouseEvent) => {
      if (event.detail > 0) blurFocusedAction();
    };
    addEventListener('pointerup', blurFocusedAction, true);
    addEventListener('click', blurAfterPointerClick, true);
    return () => {
      cancelAnimationFrame(blurFrame);
      removeEventListener('pointerup', blurFocusedAction, true);
      removeEventListener('click', blurAfterPointerClick, true);
    };
  }, [container, selector]);
}
