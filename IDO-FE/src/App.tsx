import { Layout } from "./components/Layout";
import { Loading } from "./components/ui";
import { useRoute } from "./lib";
import { Audit } from "./pages/Audit";
import { Benchmark } from "./pages/Benchmark";
import { PullRequestDetail } from "./pages/PullRequestDetail";
import { PullRequests } from "./pages/PullRequests";
import { Repositories } from "./pages/Repositories";
import { SignIn } from "./pages/SignIn";
import { SessionProvider, useSession } from "./session";
import { Empty } from "./components/ui";

function Routes() {
  const { me, checking } = useSession();
  const route = useRoute();
  if (checking) return <Loading label="Checking your session" />;
  if (!me) return <SignIn />;

  const [section, id] = route.path;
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
        <Empty title="Page not found">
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
