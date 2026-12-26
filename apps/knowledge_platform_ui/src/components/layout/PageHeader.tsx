export default function PageHeader({ title, text }: { title: string; text: string }) {
  return (
    <header className="mb-8">
      <h1 className="display text-3xl sm:text-4xl">{title}</h1>
      <span className="lead-line mt-4" aria-hidden="true" />
      <p className="mt-4 text-ink/75">{text}</p>
    </header>
  )
}
