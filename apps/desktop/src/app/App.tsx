import { Navigate, RouterProvider, createBrowserRouter } from "react-router";
import { RequireAuth, SignInPage } from "@/features/auth";
import { ChatPage } from "@/features/chat";
import { ExperimentPage } from "@/features/experiments";
import { HomePage } from "@/features/home";
import { MarketplacePage } from "@/features/marketplace";
import { NotePage } from "@/features/notes";
import { ResearchPage } from "@/features/research";
import { SchedulePage } from "@/features/schedule";
import { UsagePage } from "@/features/usage";
import { useApplyTheme } from "@/shared/theme/useApplyTheme";
import AppShell from "./shell/AppShell";
import { useStayOnDrop } from "./useStayOnDrop";

const router = createBrowserRouter([
  { path: "/sign-in", element: <SignInPage /> },
  {
    element: (
      <RequireAuth>
        <AppShell />
      </RequireAuth>
    ),
    children: [
      { path: "/", element: <HomePage /> },
      { path: "/chat", element: <ChatPage /> },
      { path: "/schedule", element: <SchedulePage /> },
      { path: "/research", element: <ResearchPage /> },
      { path: "/marketplace", element: <MarketplacePage /> },
      { path: "/usage", element: <UsagePage /> },
      { path: "/notes/*", element: <NotePage /> },
      { path: "/experiments/:name", element: <ExperimentPage /> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);

function App() {
  useApplyTheme();
  useStayOnDrop();

  return <RouterProvider router={router} />;
}

export default App;
