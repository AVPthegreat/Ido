import { motion } from "motion/react";
import { Music2, Facebook, Twitter, Youtube, Instagram } from "lucide-react";

const discover = [
  "Labs & Workshops",
  "Deep Dive Series",
  "Global Circle",
  "Resource Vault",
  "Future Roadmap",
];

const mission = ["Origin Story", "The Collective", "Newsroom Hub", "Join the Team"];

const concierge = ["Get in Touch", "Legal Privacy", "User Agreement", "Report Concern"];

function FooterLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} className="block hover:text-white transition-colors">
      {children}
    </a>
  );
}

function App() {
  return (
    <main className="relative w-full min-h-[115vh] overflow-x-hidden flex flex-col items-center font-sans selection:bg-white/20 selection:text-white">
      <video
        className="fixed inset-0 w-full h-full object-cover z-[0]"
        autoPlay
        loop
        muted
        playsInline
        src="https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/hf_20260429_114316_1c7889ad-2885-410e-b493-98119fee0ddb.mp4"
      />

      <div className="relative z-10 w-full max-w-7xl mx-auto px-6 flex flex-col flex-1">
        <div className="min-h-[115vh] flex items-center justify-center text-center">
          <button className="liquid-glass text-white text-sm px-8 py-3 rounded-full">
            Explore IDO
          </button>
        </div>

        <motion.footer
          initial={{ opacity: 0, y: 40 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 0.4, ease: "easeOut" }}
          className="liquid-glass w-full rounded-3xl p-6 md:p-10 text-white/70 mt-32 md:mt-64 mb-8"
        >
          <div className="grid grid-cols-1 md:grid-cols-12 gap-10 md:gap-12 mb-10">
            <div className="md:col-span-5">
              <div className="flex items-center gap-2 text-white">
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="24"
                  height="24"
                  viewBox="0 0 256 256"
                  fill="currentColor"
                >
                  <path d="M 4.688 136 C 68.373 136 120 187.627 120 251.312 C 120 252.883 119.967 254.445 119.905 256 L 0 256 L 0 136.096 C 1.555 136.034 3.117 136 4.688 136 Z M 251.312 136 C 252.883 136 254.445 136.034 256 136.096 L 256 256 L 136.095 256 C 136.032 254.438 136.001 252.875 136 251.312 C 136 187.627 187.627 136 251.312 136 Z M 119.905 0 C 119.967 1.555 120 3.117 120 4.688 C 120 68.373 68.373 120 4.687 120 C 3.117 120 1.555 119.967 0 119.905 L 0 0 Z M 256 119.905 C 254.445 119.967 252.883 120 251.312 120 C 187.627 120 136 68.373 136 4.687 C 136 3.117 136.033 1.555 136.095 0 L 256 0 Z" />
                </svg>
                <span className="text-xl font-medium">LUMINA</span>
              </div>
              <p className="text-sm leading-relaxed max-w-sm mt-4">
                Lumina provides premium clarity on global events and cosmic wonders - shared with
                all for free.
              </p>
            </div>

            <div className="md:col-span-7 grid grid-cols-1 sm:grid-cols-3 gap-8">
              <div>
                <h4 className="text-sm uppercase tracking-wider text-white font-medium mb-4">
                  Discover
                </h4>
                <ul className="text-xs space-y-2">
                  {discover.map((item) => (
                    <li key={item}>
                      <FooterLink href="#">{item}</FooterLink>
                    </li>
                  ))}
                </ul>
              </div>

              <div>
                <h4 className="text-sm uppercase tracking-wider text-white font-medium mb-4">
                  The Mission
                </h4>
                <ul className="text-xs space-y-2">
                  {mission.map((item) => (
                    <li key={item}>
                      <FooterLink href="#">{item}</FooterLink>
                    </li>
                  ))}
                </ul>
              </div>

              <div>
                <h4 className="text-sm uppercase tracking-wider text-white font-medium mb-4">
                  Concierge
                </h4>
                <ul className="text-xs space-y-2">
                  {concierge.map((item) => (
                    <li key={item}>
                      <FooterLink href="#">{item}</FooterLink>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>

          <div className="pt-6 border-t border-white/10 flex flex-col md:flex-row items-center justify-between gap-6 md:gap-4">
            <p className="text-[10px] uppercase tracking-widest opacity-50">
              Curated by @GotInGeorgiG
            </p>
            <div className="flex items-center gap-4">
              <span className="text-[10px] uppercase tracking-widest opacity-50">
                Join the Journey:
              </span>
              <div className="flex items-center gap-4">
                <a href="#" className="opacity-70 hover:opacity-100 transition-colors hover:text-white">
                  <Music2 size={16} />
                </a>
                <a href="#" className="opacity-70 hover:opacity-100 transition-colors hover:text-white">
                  <Facebook size={16} />
                </a>
                <a href="#" className="opacity-70 hover:opacity-100 transition-colors hover:text-white">
                  <Twitter size={16} />
                </a>
                <a href="#" className="opacity-70 hover:opacity-100 transition-colors hover:text-white">
                  <Youtube size={16} />
                </a>
                <a href="#" className="opacity-70 hover:opacity-100 transition-colors hover:text-white">
                  <Instagram size={16} />
                </a>
              </div>
            </div>
          </div>
        </motion.footer>
      </div>
    </main>
  );
}

export default App;
