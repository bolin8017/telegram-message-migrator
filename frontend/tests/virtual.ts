/** Stands in for @tanstack/react-virtual: jsdom has no layout, so the real one would render no rows. */
export function useVirtualizer({ count }: { count: number }) {
  return {
    getTotalSize: () => count * 60,
    getVirtualItems: () => Array.from({ length: count }, (_, index) => ({ index, start: index * 60 })),
    measureElement: () => {},
  };
}
