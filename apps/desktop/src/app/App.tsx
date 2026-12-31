import { Navigate, RouterProvider, createBrowserRouter } from "react-router";
import { RequireAuth, SignInPage } from "@/features/auth";
import { ChatPage } from "@/features/chat";
import { HomePage } from "@/features/home";
import { NotePage } from "@/features/notes";
import { ResearchPage } from "@/features/research";
import { useApplyTheme } from "@/shared/theme/useApplyTheme";
import AppShell from "./shell/AppShell";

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
      { path: "/research", element: <ResearchPage /> },
      { path: "/notes/*", element: <NotePage /> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);

function App() {
  useApplyTheme();

  return <RouterProvider router={router} />;
}

export default App;
