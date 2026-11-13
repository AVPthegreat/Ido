import { motion } from "motion/react";
import { ArrowRight } from "lucide-react";

// The original Ido landing page (IDO-FE, 30 Aug, commit 4a94df4), kept exactly as designed: the video
// background, the liquid-glass card and the tagline. The "Coming Soon" badge is now the way into the
// dashboard, which lives at /dashboard.
const VideoBg = () => {
  return (
    <video
      className="fixed inset-0 w-full h-full object-cover z-[0]"
      autoPlay
      loop
      muted
      playsInline
      aria-hidden="true"
      src="https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/hf_20260429_114316_1c7889ad-2885-410e-b493-98119fee0ddb.mp4"
    />
  );
};

export function Landing() {
  return (
    <main className="ido-landing relative w-full min-h-screen overflow-x-hidden flex flex-col items-center justify-center selection:bg-white/20 selection:text-white px-6">
      <VideoBg />

      <motion.div
        initial={{ opacity: 0, y: 40, scale: 0.96 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ duration: 1, ease: "easeOut" }}
        className="liquid-glass relative rounded-3xl w-full max-w-md p-10 md:p-14 text-center text-white"
      >
        <h1 className="text-6xl md:text-7xl font-medium tracking-tight text-white">Ido</h1>

        <p className="text-base md:text-lg text-white/70 mt-4 uppercase tracking-widest">
          Beyond linting. Into reasoning.
        </p>

        <div className="mt-10 flex justify-center">
          <motion.a
            href="/dashboard"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 1, delay: 0.6 }}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-full text-xs uppercase tracking-widest text-white/80 border border-white/15 bg-white/5 hover:bg-white/10 hover:text-white transition-colors"
          >
            Open dashboard
            <ArrowRight size={14} aria-hidden="true" />
          </motion.a>
        </div>
      </motion.div>
    </main>
  );
}
