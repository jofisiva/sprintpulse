import type { Metadata } from 'next';
import './globals.css';
export const metadata: Metadata = { title: 'SprintPulse · Project intelligence', description: 'Evidence-backed sprint intelligence with human review.' };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
