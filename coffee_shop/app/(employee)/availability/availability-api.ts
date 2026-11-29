export type WindowDraft = {
  day: number;
  start: string;
  end: string;
  available: boolean;
};

type AvailabilityWindow = {
  day_of_week: number;
  start_minute: number;
  end_minute: number;
  is_available: boolean;
};

type EffectiveWindow = AvailabilityWindow & {
  effective_from: string;
  effective_to: string | null;
};

function timeToMinutes(time: string): number {
  if (!/^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$/.test(time)) {
    throw new Error("Enter times in HH:MM format, using 24:00 for the end of the day.");
  }
  const [hours, minutes] = time.split(":").map(Number);
  return hours * 60 + minutes;
}

function minuteLabel(minute: number): string {
  const hours = Math.floor(minute / 60).toString().padStart(2, "0");
  return `${hours}:${(minute % 60).toString().padStart(2, "0")}`;
}

async function requestAvailability(path: string, options?: RequestInit): Promise<EffectiveWindow[]> {
  const response = await fetch(`/api/me/availability${path}`, {
    ...options,
    credentials: "same-origin",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : body?.detail?.[0]?.msg;
    throw new Error(detail ?? "Could not load or save availability.");
  }
  const payload = await response.json() as { windows: EffectiveWindow[] };
  return payload.windows;
}

export async function readAvailability(start: string, signal?: AbortSignal) {
  return availabilityDraft(await requestAvailability(
    `?effective_from=${encodeURIComponent(start)}`, { signal },
  ));
}

export async function saveAvailability(start: string, end: string, rows: WindowDraft[]) {
  const windows = rows.map((row) => {
    const start = timeToMinutes(row.start);
    const end = timeToMinutes(row.end);
    if (end <= start) throw new Error("Each window must end after it starts.");
    return { day_of_week: row.day, start_minute: start, end_minute: end, is_available: row.available };
  });
  return availabilityDraft(await requestAvailability("", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ effective_from: start, effective_to: end || null, windows }),
  }));
}

function availabilityDraft(windows: EffectiveWindow[]) {
  const end = windows[0]?.effective_to ?? "";
  return {
    end: windows.every((window) => (window.effective_to ?? "") === end) ? end : "",
    rows: windows.map((row): WindowDraft => ({
      day: row.day_of_week,
      start: minuteLabel(row.start_minute),
      end: minuteLabel(row.end_minute),
      available: row.is_available,
    })),
  };
}
