import type { ReactNode } from 'react';

interface ChoiceCardProps {
  name: string;
  label: string;
  description: string;
  checked: boolean;
  onSelect: () => void;
  children?: ReactNode;
}

/** One of several choices, with a line that says what it does. */
export default function ChoiceCard({ name, label, description, checked, onSelect, children }: ChoiceCardProps) {
  return (
    <div className={`rounded-box border p-3 transition-colors ${checked ? 'border-primary bg-primary/5' : 'border-base-300'}`}>
      <label className="flex items-start gap-3 cursor-pointer">
        <input
          type="radio"
          name={name}
          className="radio radio-primary radio-sm mt-0.5"
          checked={checked}
          onChange={onSelect}
        />
        <span className="min-w-0">
          <span className="block text-sm font-medium">{label}</span>
          <span className="block text-xs text-base-content/60">{description}</span>
        </span>
      </label>
      {children}
    </div>
  );
}
