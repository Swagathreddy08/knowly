"use client";

import { FormEvent, useEffect, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "/api";
const TOKEN_KEY = "knowly_token";
const TENANT_KEY = "knowly_tenant";

type DocumentItem = {
  id: string;
  filename: string;
  status: "uploaded" | "processing" | "indexed" | "failed";
  chunk_count: number;
  error: string | null;
};

type Citation = {
  document_id: string;
  filename: string;
  chunk_index: number;
  excerpt: string;
};

const documentStatusLabels: Record<DocumentItem["status"], string> = {
  uploaded: "Waiting to process",
  processing: "Reading document",
  indexed: "Ready to search",
  failed: "Could not process",
};

async function readError(response: Response, fallback: string) {
  try {
    const body = await response.json();
    return typeof body.detail === "string" ? body.detail : fallback;
  } catch {
    return fallback;
  }
}

export default function Home() {
  const [token, setToken] = useState("");
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [citations, setCitations] = useState<Citation[]>([]);
  const [error, setError] = useState("");
  const [isUploading, setIsUploading] = useState(false);
  const [isAsking, setIsAsking] = useState(false);
  const [authMode, setAuthMode] = useState<"register" | "login">("register");
  const [tenantId, setTenantId] = useState("");

  useEffect(() => {
    setToken(localStorage.getItem(TOKEN_KEY) || "");
    setTenantId(localStorage.getItem(TENANT_KEY) || "");
  }, []);

  useEffect(() => {
    if (!token) return;

    async function loadDocuments() {
      const response = await fetch(`${API_URL}/documents`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (response.ok) {
        setDocuments(await response.json());
      } else if (response.status === 401) {
        localStorage.removeItem(TOKEN_KEY);
        setToken("");
      }
    }

    void loadDocuments();
    const interval = window.setInterval(() => void loadDocuments(), 3000);
    return () => window.clearInterval(interval);
  }, [token]);

  async function register(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");

    const data = new FormData(event.currentTarget);
    let response: Response;
    try {
      response = await fetch(`${API_URL}/auth/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tenant_name: data.get("tenant"),
          email: data.get("email"),
          password: data.get("password"),
        }),
      });
    } catch {
      setError("We could not reach the service. Please try again.");
      return;
    }
    const body = await response.json();

    if (!response.ok) {
      setError(typeof body.detail === "string" ? body.detail : "We could not create this workspace.");
      return;
    }

    localStorage.setItem(TOKEN_KEY, body.access_token);
    localStorage.setItem(TENANT_KEY, body.tenant_id);
    setToken(body.access_token);
    setTenantId(body.tenant_id);
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");

    const data = new FormData(event.currentTarget);
    let response: Response;
    try {
      response = await fetch(`${API_URL}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tenant_id: data.get("tenant_id"),
          email: data.get("email"),
          password: data.get("password"),
        }),
      });
    } catch {
      setError("We could not reach the service. Please try again.");
      return;
    }
    const body = await response.json();

    if (!response.ok) {
      setError(typeof body.detail === "string" ? body.detail : "We could not sign you in.");
      return;
    }

    localStorage.setItem(TOKEN_KEY, body.access_token);
    localStorage.setItem(TENANT_KEY, body.tenant_id);
    setToken(body.access_token);
    setTenantId(body.tenant_id);
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    const data = new FormData(event.currentTarget);
    const file = data.get("file") as File;
    if (!file?.size) return;
    setIsUploading(true);
    let response: Response;
    try {
      response = await fetch(`${API_URL}/documents`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: data,
      });
    } catch {
      setIsUploading(false);
      setError("The upload could not be completed. Please try again.");
      return;
    }
    setIsUploading(false);
    if (!response.ok) {
      setError(await readError(response, "We could not upload this document."));
      return;
    }
    const document = await response.json();
    setDocuments((current) => [document, ...current]);
  }

  async function ask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setIsAsking(true);
    let response: Response;
    try {
      response = await fetch(`${API_URL}/chat/query`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ question, top_k: 5 }),
      });
    } catch {
      setIsAsking(false);
      setError("We could not answer that just now. Please try again.");
      return;
    }
    setIsAsking(false);
    const body = await response.json();
    if (!response.ok) {
      setError(typeof body.detail === "string" ? body.detail : "We could not answer that question.");
      return;
    }
    setAnswer(body.answer);
    setCitations(body.citations);
  }

  function logout() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(TENANT_KEY);
    setToken("");
    setTenantId("");
  }

  if (!token) {
    return (
      <main className="auth card">
        <h1>Welcome to <span style={{ color: "#4f67d7" }}>Knowly</span></h1>
        {authMode === "register" ? (
          <>
            <p>Bring your team's documents together, then ask questions in plain language.</p>
            <form onSubmit={register}>
              <input name="tenant" placeholder="Workspace name" required minLength={2} />
              <input name="email" type="email" placeholder="Email address" required />
              <input name="password" type="password" placeholder="Choose a password (12+ characters)" required minLength={12} />
              <button type="submit">Create my workspace</button>
            </form>
            <button className="text-button" type="button" onClick={() => { setError(""); setAuthMode("login"); }}>
              Sign in to an existing workspace
            </button>
          </>
        ) : (
          <>
            <p>Sign in to your workspace.</p>
            <form onSubmit={login}>
              <input name="tenant_id" placeholder="Workspace tenant ID" required />
              <input name="email" type="email" placeholder="Work email" required />
              <input name="password" type="password" placeholder="Password" required />
              <button type="submit">Sign in</button>
            </form>
            <button className="text-button" type="button" onClick={() => { setError(""); setAuthMode("register"); }}>
              Create a workspace
            </button>
          </>
        )}
        {error && <p className="error">{error}</p>}
      </main>
    );
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">Knowly<span>.</span></div>
        <h2>Your documents</h2>
        {documents.length === 0 && <p className="empty-state">No documents yet. Add one to get started.</p>}
        {documents.map((document) => (
          <div className="document" key={document.id}>
            <div>{document.filename}</div>
            <div className="document-status">
              {documentStatusLabels[document.status]}
              {document.status === "indexed" && ` · ${document.chunk_count} sections`}
            </div>
            {document.status === "failed" && document.error && (
              <div className="document-error">{document.error}</div>
            )}
          </div>
        ))}
      </aside>

      <main className="main">
        <div className="topbar">
          <h1>Research assistant</h1>
          {tenantId && <span className="tenant-id">Workspace: {tenantId}</span>}
          <button type="button" onClick={logout}>Sign out</button>
        </div>

        <section className="card" style={{ marginTop: 24 }}>
          <h2>Add a document</h2>
          <p className="section-help">PDF, Word, CSV, or plain text documents are supported.</p>
          <form className="upload-row" onSubmit={upload}>
            <input name="file" type="file" accept=".pdf,.docx,.csv,.txt" required />
            <button type="submit" disabled={isUploading}>{isUploading ? "Uploading..." : "Add document"}</button>
          </form>
        </section>

        <section className="card" style={{ marginTop: 16 }}>
          <h2>Ask your documents</h2>
          <p className="section-help">Answers are drawn from the documents in this workspace.</p>
          <form className="query-row" onSubmit={ask}>
            <input
              type="text"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="What would you like to know?"
              minLength={3}
              maxLength={4000}
              required
            />
            <button type="submit" disabled={isAsking}>{isAsking ? "Thinking..." : "Ask"}</button>
          </form>

          {answer && <div className="answer">{answer}</div>}
          {citations.length > 0 && (
            <div className="citations">
              {citations.map((citation) => (
                <div className="citation" key={`${citation.document_id}-${citation.chunk_index}`}>
                  <strong>{citation.filename} · chunk {citation.chunk_index + 1}</strong>
                  <p>{citation.excerpt}</p>
                </div>
              ))}
            </div>
          )}
          {error && <p className="error">{error}</p>}
        </section>
      </main>
    </div>
  );
}
