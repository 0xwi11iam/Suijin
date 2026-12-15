/** Announces `message` politely to screen readers without showing anything. */
export function LiveRegion({ message }: { message: string }) {
  return (
    <span className="sr-only" role="status" aria-live="polite">
      {message}
    </span>
  );
}
