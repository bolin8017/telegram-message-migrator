import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, render } from '@testing-library/react';
import { StrictMode } from 'react';
import FloodWaitTimer from '../../src/components/FloodWaitTimer';

afterEach(() => {
  vi.useRealTimers();
});

describe('FloodWaitTimer', () => {
  it('reports expiry once when the countdown ends, also under StrictMode', () => {
    vi.useFakeTimers();
    const onExpire = vi.fn();
    render(
      <StrictMode>
        <FloodWaitTimer seconds={3} onExpire={onExpire} />
      </StrictMode>,
    );

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(onExpire).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(onExpire).toHaveBeenCalledTimes(1);
  });

  it('keeps counting when the parent re-renders with a new callback', () => {
    vi.useFakeTimers();
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = render(<FloodWaitTimer seconds={2} onExpire={first} />);

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    rerender(<FloodWaitTimer seconds={2} onExpire={second} />);
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });
});
