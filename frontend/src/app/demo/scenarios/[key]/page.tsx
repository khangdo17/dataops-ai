import Link from "next/link";
import { notFound } from "next/navigation";
import { Walkthrough } from "@/components/demo/Walkthrough";
import { SCENARIOS } from "@/demo/data";

export const dynamicParams = false;

export function generateStaticParams() {
  return SCENARIOS.map((s) => ({ key: s.key }));
}

export default async function ScenarioPage({ params }: { params: Promise<{ key: string }> }) {
  const { key } = await params;
  const scenario = SCENARIOS.find((s) => s.key === key);
  if (!scenario) notFound();
  return (
    <>
      <p className="back">
        <Link href="/demo">Back to dashboard</Link>
      </p>
      <Walkthrough key={scenario.key} scenario={scenario} />
    </>
  );
}
