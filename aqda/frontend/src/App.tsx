import { BrowserRouter, Routes, Route, useParams } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ProjectList } from './pages/ProjectList';
import { ProjectView } from './pages/ProjectView';
import { SettingsPage } from './pages/SettingsPage';
import { ErrorBoundary } from './components/ErrorBoundary';

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

// The workspace of one project. Going straight from one project to another (after a
// choice between two versions, or with the browser's Back button) starts it afresh, so
// that filters, selections and AI results of one project never show up in the other.
function ProjectWorkspace() {
  const { projectId } = useParams();
  return <ProjectView key={projectId} />;
}

export default function App() {
  return (
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<ProjectList />} />
            <Route path="/project/:projectId/*" element={<ProjectWorkspace />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </BrowserRouter>
      </QueryClientProvider>
    </ErrorBoundary>
  );
}
