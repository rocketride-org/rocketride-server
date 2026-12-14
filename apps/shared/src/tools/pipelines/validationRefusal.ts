// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A validate call the server refused, as the validation result an editor shows.
 *
 * The canvas and the node panel read a validate reply's `errors`; they never
 * expect a rejected promise. A refusal -- a pipeline saved without its format
 * marker, a request the server could not take -- answers its message as one
 * pipeline-level error (no component id), so the sentence shows where
 * validation errors are shown, as text.
 */

/** One pipeline-level validation error. */
export interface IValidationRefusalError {
	message: string;
}

/** The validation result a refusal answers. */
export interface IValidationRefusal {
	errors: IValidationRefusalError[];
	warnings: never[];
}

/**
 * The validation result for a validate call that was refused.
 *
 * @param err - What the call rejected with.
 * @returns One pipeline-level error carrying the refusal's message; none when it carried no text.
 */
export function validationRefusal(err: unknown): IValidationRefusal {
	const message = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
	return { errors: message.trim() ? [{ message }] : [], warnings: [] };
}

/**
 * Runs a validate call so it always resolves: its reply as given, or a
 * refusal's sentence as a pipeline-level error. A call that throws before it
 * returns a promise is a refusal too.
 *
 * @param call - The validate call.
 * @returns The reply, or the refusal's result.
 */
export async function validatedOrRefusal<T>(call: () => Promise<T>): Promise<T | IValidationRefusal> {
	try {
		return await call();
	} catch (err) {
		return validationRefusal(err);
	}
}

/** The one client method the editor's validate uses. */
export interface IValidateClient {
	validate(args: { pipeline: Record<string, unknown> }): Promise<unknown>;
}

/**
 * The editor frame's validate: on the connected client, a clean result with
 * none, and never a rejection (see {@link validatedOrRefusal}).
 *
 * @param client - The connected client, or none.
 * @param pipeline - The pipeline (or single-component payload) to validate.
 * @returns The reply, a clean result, or the refusal's result.
 */
export function validateOnClient(client: IValidateClient | null | undefined, pipeline: Record<string, unknown>): Promise<unknown> {
	if (!client) return Promise.resolve({ errors: [], warnings: [] });
	return validatedOrRefusal(() => client.validate({ pipeline }));
}
