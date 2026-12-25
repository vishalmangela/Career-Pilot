"use client";

import { Tabs } from "@/components/ui/dialog";
import { PageHeader } from "@/components/ui/layout";
import { Compare } from "@/features/providers/compare";
import { Providers } from "@/features/providers/providers";
import { SpeechEngines } from "@/features/providers/speech";
import { useTabParam } from "@/lib/use-tab";

const TABS = ["models", "speech", "compare"] as const;

export default function ProvidersPage() {
  const [tab, setTab] = useTabParam("models", TABS);
  return (
    <>
      <PageHeader title="Providers" lead="The language models and speech engines CareerPilot may use, where each sends data, and how far each has actually been exercised." />
      <Tabs
        label="Providers"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "models", label: "Model providers", content: <Providers /> },
          { value: "speech", label: "Speech engines", content: <SpeechEngines /> },
          { value: "compare", label: "Compare", content: <Compare /> },
        ]}
      />
    </>
  );
}
