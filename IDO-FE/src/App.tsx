import { Compass } from "lucide-react";
import { Layout } from "./components/Layout";
import { Empty, Loading } from "./components/ui";
import { useRoute } from "./lib";
import { Audit } from "./pages/Audit";
import { Benchmark } from "./pages/Benchmark";
import { HowItWorks } from "./pages/HowItWorks";
import { PullRequestDetail } from "./pages/PullRequestDetail";
import { PullRequests } from "./pages/PullRequests";
import { Repositories } from "./pages/Repositories";
import { SignIn } from "./pages/SignIn";
import { SessionProvider, useSession } from "./session";

function Routes() {
  const { me, checking } = useSession();
  const route = useRoute();
  const [section, id] = route.path;
  if (checking)
    return (
      <div className="grid min-h-full place-items-center">
        <div aria-hidden className="ido-backdrop" />
        <Loading label="Checking your session" />
      </div>
    );
  // "How Ido works" is public: it explains the product before anyone has a key.
  if (section === "how-it-works")
    return (
      <Layout>
        <HowItWorks />
      </Layout>
    );
  if (!me) return <SignIn />;

  let page;
  switch (section ?? "repositories") {
    case "repositories":
      page = <Repositories />;
      break;
    case "pulls":
      page = id && /^\d+$/.test(id) ? <PullRequestDetail key={id} id={Number(id)} /> : <PullRequests />;
      break;
    case "audit":
      page = <Audit />;
      break;
    case "benchmark":
      page = <Benchmark />;
      break;
    default:
      page = (
        <Empty title="Page not found" icon={Compass}>
          This address does not match a dashboard page.{" "}
          <a className="link" href="#/repositories">
            Go to repositories
          </a>
        </Empty>
      );
  }
  return <Layout>{page}</Layout>;
}

export default function App() {
  return (
    <SessionProvider>
      <Routes />
    </SessionProvider>
  );
}
