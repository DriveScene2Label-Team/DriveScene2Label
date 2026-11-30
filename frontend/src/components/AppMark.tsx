import { Link } from 'react-router';
import { Icon } from './Icon';

export function AppMark({ to, label = 'DriveScene2Label 씬 목록' }: { to: string; label?: string }) {
  return (
    <Link className="app-mark" to={to} aria-label={label}>
      <span className="mark"><Icon name="cube" /></span>DriveScene2Label
    </Link>
  );
}
