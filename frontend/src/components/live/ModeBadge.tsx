'use client';

interface ModeBadgeProps {
  mode: 'paper' | 'live';
  shadowMode?: boolean;
}

export function ModeBadge({ mode, shadowMode }: ModeBadgeProps) {
  const label = mode === 'live' && shadowMode ? 'Shadow' : mode === 'live' ? 'Live' : 'Paper';
  const color = label === 'Live' ? 'bg-green-500' : label === 'Shadow' ? 'bg-amber-500' : 'bg-gray-500';
  return (
    <span className={`${color} text-white text-xs px-2 py-1 rounded`}>
      {label}
    </span>
  );
}
