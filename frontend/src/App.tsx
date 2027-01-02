import { Route, Routes } from "react-router";
import { Layout } from "./components/Layout";
import { AskPage } from "./pages/AskPage";

export function App() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<AskPage />} />
        <Route path="*" element={<AskPage />} />
      </Routes>
    </Layout>
  );
}
