import LandingPage from './features/landing/LandingPage.jsx';
import OwnerChatPage from './features/assistant/OwnerChatPage.jsx';
import SetupPage from './features/setup/SetupPage.jsx';
import StaffPortal from './features/staff/StaffPortal.jsx';
import CustomerStorefront from './features/storefront/CustomerStorefront.jsx';
import { useOwnerSession } from './auth/OwnerSession.jsx';

export default function App() {
  const { session, authenticate, signOut, updateOwnerProfile } = useOwnerSession();
  const route = window.location.pathname.replace(/\/+$/, '') || '/';
  if (route === '/welcome') return <LandingPage />;
  if (route === '/staff') return <StaffPortal />;
  if (route === '/owner') return session
    ? <OwnerChatPage key={session.owner.id} session={session} onLogout={signOut} onProfileSaved={updateOwnerProfile} />
    : <SetupPage onAuthenticated={authenticate} />;
  if (route === '/') return <CustomerStorefront />;
  return <main className="route-missing"><h1>Page not found</h1><p>Open the <a href="/">customer shop</a> or <a href="/owner">owner portal</a>.</p></main>;
}
