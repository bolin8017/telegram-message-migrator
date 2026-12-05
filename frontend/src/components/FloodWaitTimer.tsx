import { useEffect, useRef, useState } from 'react';

interface FloodWaitTimerProps {
  seconds: number;
  onExpire: () => void;
}

export default function FloodWaitTimer({ seconds, onExpire }: FloodWaitTimerProps) {
  const [remaining, setRemaining] = useState(seconds);
  // Latest callback, without restarting the countdown when the parent re-renders.
  const onExpireRef = useRef(onExpire);
  useEffect(() => {
    onExpireRef.current = onExpire;
  });

  useEffect(() => {
    const timer = setInterval(() => setRemaining((prev) => Math.max(prev - 1, 0)), 1000);
    return () => clearInterval(timer);
  }, []);

  // Report expiry from an effect, not from inside the state updater: updaters
  // must be pure (React may run them twice).
  useEffect(() => {
    if (remaining === 0) onExpireRef.current();
  }, [remaining]);

  const mins = Math.floor(remaining / 60);
  const secs = remaining % 60;

  return (
    <div className="alert alert-warning">
      <span>
        Rate limited by Telegram. Please wait {mins}:{secs.toString().padStart(2, '0')}
      </span>
    </div>
  );
}
