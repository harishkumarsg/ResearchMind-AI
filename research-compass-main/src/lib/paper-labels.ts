import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  fileLabel,
  findPaperTitles,
  getPapersDetailed,
  needsTitleLookup,
  type PaperDetail,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { queryKeys } from "@/lib/query-keys";

/**
 * Real paper titles, shown in place of file names.
 *
 * Answers, sources, search results and routes still name papers by file
 * name (papers.title), which stays the identity. These helpers only
 * change what is rendered: the title read from the PDF when there is one,
 * otherwise the file name as before.
 */

/**
 * The on-screen name for a paper known only by its file name.
 *
 * Two different PDFs can share a file name. When their titles disagree
 * there is no telling which one is meant, so the file name is kept.
 */
export function labelForFile(papers: PaperDetail[] | undefined, fileName: string): string {
  const titles = (papers ?? [])
    .filter((paper) => paper.title === fileName)
    .map((paper) => paper.display_title?.trim() ?? "")
    .filter((title) => title.length > 0);
  if (titles.length > 0 && titles.every((title) => title === titles[0])) {
    return titles[0];
  }
  return fileLabel(fileName);
}

/**
 * A function from file name to on-screen name. Reads the same cached
 * library list as the sidebar, so it costs no extra request.
 */
export function usePaperLabels(): (fileName: string) => string {
  const { user } = useAuth();
  const userId = user?.id;
  const { data } = useQuery({
    queryKey: queryKeys.papersDetailed(userId),
    queryFn: getPapersDetailed,
    staleTime: 30_000,
    enabled: !!userId,
  });
  return (fileName: string) => labelForFile(data, fileName);
}

/** Requests per lookup; each reads up to ten papers. */
export const MAX_TITLE_LOOKUP_ROUNDS = 5;

/** Users whose lookup has already run in this tab. */
const lookedUp = new Set<string>();

/** For tests: forget which users have been looked up. */
export function resetTitleLookups(): void {
  lookedUp.clear();
}

/**
 * Papers uploaded before titles were stored know only their file name.
 * The first time a signed-in user's library shows one, their titles are
 * looked up once in the background (page 1 of each PDF, no re-index),
 * then the library list is fetched again so the titles appear.
 *
 * At most once per user per tab, and it stops as soon as a request
 * makes no progress, so a PDF Storage cannot serve is not asked for in a
 * loop. A failure is silent: the file names simply stay.
 */
export function useFindMissingTitles(userId: string | undefined, papers: PaperDetail[]): void {
  const qc = useQueryClient();
  const missing = papers.some(needsTitleLookup);

  useEffect(() => {
    if (!userId || !missing || lookedUp.has(userId)) return;
    lookedUp.add(userId);

    void (async () => {
      try {
        let previous = Number.POSITIVE_INFINITY;
        for (let round = 0; round < MAX_TITLE_LOOKUP_ROUNDS; round += 1) {
          const result = await findPaperTitles();
          if (result.checked === 0 || result.remaining === 0 || result.remaining >= previous) {
            break;
          }
          previous = result.remaining;
        }
      } catch {
        // Titles are a nicety: on any failure the file names stay.
      } finally {
        qc.invalidateQueries({ queryKey: queryKeys.papersDetailed(userId) });
      }
    })();
  }, [userId, missing, qc]);
}
