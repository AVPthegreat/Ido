import { Compass } from "lucide-react";
import { Layout } from "./components/Layout";
import { PublicShell } from "./components/PublicShell";
import { Empty, Loading } from "./components/ui";
import { useRoute } from "./lib";
import { Acceptance } from "./pages/Acceptance";
import { Audit } from "./pages/Audit";
import { Benchmark } from "./pages/Benchmark";
import { Concepts } from "./pages/Concepts";
import { Configuration } from "./pages/Configuration";
import { Findings } from "./pages/Findings";
import { Overview } from "./pages/Overview";
import { RepositoryDetail } from "./pages/RepositoryDetail";
import { HowItWorks } from "./pages/HowItWorks";
import { PullRequestDetail } from "./pages/PullRequestDetail";
import { PullRequests } from "./pages/PullRequests";
import { Repositories } from "./pages/Repositories";
import { SignIn } from "./pages/SignIn";
import { TeamPage } from "./pages/Team";
import { Teaching } from "./pages/Teaching";
import { Trust } from "./pages/Trust";
import { Usage } from "./pages/Usage";
import { SessionProvider, useSession } from "./session";

function Routes() {
  const { me, checking } = useSession();
  const route = useRoute();
  const [section, id] = route.path;
  if (checking)
    return (
      <div className="lp lp-pub lp-grid grid min-h-screen place-items-center">
        <Loading label="Checking your session" />
      </div>
    );
  // "How Ido works" and the Benchmark are public: they explain the product and its measured
  // accuracy before anyone has a key. The benchmark results endpoints are public, read-only
  // aggregates; the part of the Benchmark page that needs a key is hidden when signed out.
  // Signed out, these pages wear the landing-page look (PublicShell); signed in, the dashboard frame.
  const Public = me ? Layout : PublicShell;
  if (section === "how-it-works")
    return (
      <Public>
        <HowItWorks />
      </Public>
    );
  // Configuration (.ido.yml) is public too: a CTO or a college can read what they can switch.
  if (section === "configuration")
    return (
      <Public>
        <Configuration />
      </Public>
    );
  // The concept glossary is public: students follow its links from teaching-mode PR comments.
  if (section === "concepts")
    return (
      <Public>
        <Concepts key={id ?? ""} id={id} />
      </Public>
    );
  if (section === "benchmark" && !me)
    return (
      <PublicShell>
        <Benchmark />
      </PublicShell>
    );
  if (!me) return <SignIn />;

  let page;
  switch (section ?? "overview") {
    case "signin": // signed in already (e.g. back from GitHub): show the start page
    case "oauth":
    case "overview":
      page = <Overview />;
      break;
    case "repositories":
      page = id && /^\d+$/.test(id) ? <RepositoryDetail key={id} id={Number(id)} /> : <Repositories />;
      break;
    case "findings":
      page = <Findings />;
      break;
    case "pulls":
      page = id && /^\d+$/.test(id) ? <PullRequestDetail key={id} id={Number(id)} /> : <PullRequests />;
      break;
    case "audit":
      page = <Audit />;
      break;
    case "usage":
      page = <Usage />;
      break;
    case "team":
      page = <TeamPage />;
      break;
    case "acceptance":
      page = <Acceptance />;
      break;
    case "teaching":
      page = <Teaching />;
      break;
    case "benchmark":
      page = <Benchmark />;
      break;
    case "trust":
      page = <Trust />;
      break;
    default:
      page = (
        <Empty title="Page not found" icon={Compass}>
          This address does not match a dashboard page.{" "}
          <a className="link" href="#/overview">
            Go to the overview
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
