import { readingGoes } from "./readingGoes";

/**
 * Where the text Heliox Live reads goes, said for the model this person uses and their `share_screen_text`
 * (docs/SECURITY_DESIGN.md, "Where it goes"). `sharing` is undefined until the daemon's settings are in: what is said
 * then holds for every setting.
 */
export function typedTextGoes(model: Parameters<typeof readingGoes>[0], elsewhere = "", sharing?: string): string {
  const stays = "The text it reads stays on this computer and in memory";
  const card = 'Pressing "Ask Heliox" on a card, or saying "fix it", sends that card\'s request to your model.';
  if (sharing === undefined)
    return (
      `${stays}, except the end of the field you are typing in: it can go to your model with a question you ask, ` +
      `by default only to a model on this computer, and to another one only if you turned that on. ${card}`
    );
  const { key, where } = readingGoes(model, elsewhere);
  const here = key === "goes_here" || key === "goes_backup";
  if (sharing === "off" || (sharing !== "on" && !here)) return `${stays}. ${card}`;
  if (here) {
    const backup =
      key === "goes_backup"
        ? ` If that model does not answer, your request goes to ${where} instead, with the last things you and Heliox said.`
        : "";
    return (
      `${stays}. The end of the field you are typing in goes to your model, which runs on this computer, only with a ` +
      `question you ask.${backup} ${card}`
    );
  }
  const place =
    key === "goes_elsewhere"
      ? `your model on another computer (${where})`
      : key === "goes_cloud"
        ? where
        : "the cloud model you chose";
  return (
    `${stays}, except the end of the field you are typing in: it goes to ${place} with a question you ask, because ` +
    `share_screen_text is on in config.toml. ${card}`
  );
}
