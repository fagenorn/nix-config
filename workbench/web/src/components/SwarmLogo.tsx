interface Props {
  size?: number;
  className?: string;
}

/**
 * Custom Swarm brand mark: three parallel trajectories converging cleanly
 * into a single leading diamond apex — representing concurrent agents
 * landing cleanly onto main.
 */
export function SwarmLogo({ size = 24, className = "" }: Props) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <rect width="32" height="32" rx="8" fill="#141417" />
      <rect x="0.75" y="0.75" width="30.5" height="30.5" rx="7.25" stroke="#27272A" strokeWidth="1.25" />
      <path
        d="M8.5 10.5C13.5 10.5 15.5 16 22.5 16"
        stroke="#A1A1AA"
        strokeOpacity="0.45"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M8.5 16H22.5"
        stroke="#D4D4D8"
        strokeOpacity="0.7"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M8.5 21.5C13.5 21.5 15.5 16 22.5 16"
        stroke="#A1A1AA"
        strokeOpacity="0.45"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <circle cx="8.5" cy="10.5" r="1.9" fill="#A1A1AA" />
      <circle cx="8.5" cy="16" r="1.9" fill="#E4E4E7" />
      <circle cx="8.5" cy="21.5" r="1.9" fill="#A1A1AA" />
      <path d="M22.5 12.75L25.75 16L22.5 19.25L19.25 16L22.5 12.75Z" fill="#FAFAFA" />
    </svg>
  );
}
