import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Remove the screen of one test before the next one starts.
afterEach(cleanup);
